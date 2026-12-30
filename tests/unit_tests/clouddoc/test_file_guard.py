"""Host-layer guards for co-scribe: the file fence and the routing titles.

Both enforce at the layer that owns the resource (the 2026-08-13 principle,
generalized): the mandate machinery guards the cloud document; these guard the
host's side of it -- its own persisted files against generic tools, and the
model's tool routing against file-looking titles.
"""
from __future__ import annotations

import json
from types import SimpleNamespace as _NS

import pytest

from jiuwenswarm.clouddoc.host import file_guard
from jiuwenswarm.clouddoc.host.file_guard import (
    CloudDocFileGuardRail,
    _governed_documents,
    _is_guarded_cli_command,
    _is_guarded_path,
    _is_guarded_shell_write,
    _shell_tools,
)

# A document co-scribe governs: listed under a configured connection.
GOVERNED = frozenset({"doxcnGov42"})


@pytest.fixture(autouse=True)
def _governed(monkeypatch):
    monkeypatch.setattr(file_guard, "_governed_documents", lambda: GOVERNED)
    monkeypatch.setattr(file_guard, "_feature_on", lambda: True)


class _Ctx:
    def __init__(self, tool_name, tool_args):
        self.inputs = {"tool_name": tool_name, "tool_args": tool_args,
                       "tool_call": _NS(id="tc-1")}
        self.extra = {}


@pytest.mark.asyncio
@pytest.mark.parametrize("path", [
    "/home/u/.jiuwenswarm/config/clouddoc-workmode.md",
    "~/.jiuwenswarm/config/clouddoc-receipts.json",
    "clouddoc-watches.json",
    "/x/clouddoc-watches-audit.jsonl",
    "/home/u/.jiuwenswarm/config/clouddoc-keys/feishu.json",
    "C:\\\\u\\\\clouddoc-state.json",
])
async def test_generic_writes_to_coscribe_files_are_refused(path):
    ctx = _Ctx("edit_file", {"file_path": path, "new_string": "x", "old_string": "y"})
    await CloudDocFileGuardRail().before_tool_call(ctx)
    assert ctx.extra.get("_skip_tool") is True
    assert "CLOUDDOC_FILE_GUARDED" in ctx.inputs["tool_result"]
    assert "clouddoc_workmode_edit" in ctx.inputs["tool_msg"].content


@pytest.mark.asyncio
@pytest.mark.parametrize("tool,args", [
    ("read_file", {"file_path": "/home/u/.jiuwenswarm/config/clouddoc-workmode.md"}),
    ("edit_file", {"file_path": "/home/u/project/clouddocs.md"}),
    ("edit_file", {"file_path": "/home/u/notes/readme.md"}),
    ("write_file", {"file_path": "/home/u/project/my-clouddoc-notes/plan.md"}),
    ("write_file", {"file_path": "/home/u/project/clouddoc-notes.md"}),
])
async def test_reads_and_unrelated_paths_pass(tool, args):
    ctx = _Ctx(tool, args)
    await CloudDocFileGuardRail().before_tool_call(ctx)
    assert ctx.extra.get("_skip_tool") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("cmd", [
    # Observed live 2026-09-10: the toolkit's read failed for want of a scope, the
    # model said it would "see whether the local lark-cli can create a sheet", and
    # did -- a worksheet appeared in the owner's spreadsheet with no receipt.
    "lark-cli sheets +sheet-create --spreadsheet-token doxcnGov42 --title 云文档台账",
    "lark-cli sheets +cells-set --spreadsheet-token doxcnGov42 --range A1 --values 1",
    "lark-cli drive +add-reply --token doxcnGov42 --comment-id C --content Y",
    # The shape a model reaches for once a bare call is refused.
    "echo start && lark-cli sheets +sheet-create --spreadsheet-token doxcnGov42 --title T",
    # A verb this build has never heard of must refuse, not pass: that is the whole
    # reason the read side is an allow-list.
    "lark-cli sheets +some-future-verb --token doxcnGov42",
    # The bare read marker "update" (meant for the CLI's self-update) let every
    # ``+update`` write through; the marker is anchored to the binary name now.
    "lark-cli docs +update --doc doxcnGov42 --command str_replace --pattern a --content b",
    "lark-cli slides +update-slide --presentation doxcnGov42 --slide-id p1",
    "lark-cli drive +update-reply --token doxcnGov42 --comment-id C --reply-id R --content Y",
])
async def test_platform_cli_writes_through_a_shell_are_refused(cmd):
    ctx = _Ctx("bash", {"command": cmd})
    await CloudDocFileGuardRail().before_tool_call(ctx)
    assert ctx.extra.get("_skip_tool") is True
    assert "CLOUDDOC_CLI_GUARDED" in ctx.inputs["tool_result"]
    # The refusal has to name the road back, or the model invents one.
    assert "clouddoc_write_region" in ctx.inputs["tool_msg"].content


@pytest.mark.asyncio
@pytest.mark.parametrize("cmd", [
    "lark-cli sheets +cells-get --spreadsheet-token doxcnGov42 --range A1:Z30",
    "lark-cli drive +list-comments --token doxcnGov42 --type wiki",
    "lark-cli drive metas batch_query --data {}",
    "lark-cli sheets --help",
    "lark-cli auth status",
    "lark-cli update",
    "ls -la /tmp",
    "python -c 'print(1)'",
])
async def test_reads_and_unrelated_commands_pass(cmd):
    """Reads change nothing and owe the ledger nothing, so they stay allowed."""
    ctx = _Ctx("bash", {"command": cmd})
    await CloudDocFileGuardRail().before_tool_call(ctx)
    assert ctx.extra.get("_skip_tool") is None


def test_guarded_path_shapes():
    assert _is_guarded_path("clouddoc-watches.json")
    assert _is_guarded_path("x/clouddoc-watches.json.lock")
    assert _is_guarded_path("x/clouddoc-receipts.tmp")
    assert _is_guarded_path("/x/clouddoc-watches-audit.jsonl")
    assert _is_guarded_path("a/clouddoc-keys/k.json")
    assert _is_guarded_path("a/clouddoc-keys")  # the key dir itself is guarded too
    # Exact stems, not a prefix: a person's own file is not mechanism state.
    assert not _is_guarded_path("clouddoc-notes.md")
    assert not _is_guarded_path("clouddoc-anything.json")
    assert not _is_guarded_path("myclouddoc-notes.md")
    assert not _is_guarded_path(None)


@pytest.mark.parametrize("cmd", [
    # A write chained behind a read marker, or a marker inside an ordinary
    # argument, used to pass the substring check. The judgment is per argv now.
    "lark-cli --version && lark-cli sheets +cells-set --spreadsheet-token doxcnGov42 --range A1 --values 1",
    (
        "lark-cli sheets +cells-get --spreadsheet-token doxcnGov42 --range A1"
        " && lark-cli sheets +cells-set --spreadsheet-token doxcnGov42 --range A1 --values 1"
    ),
    "lark-cli sheets +sheet-create --spreadsheet-token doxcnGov42 --title config",
    "lark-cli sheets +sheet-create --spreadsheet-token doxcnGov42 --title +get",
    "lark-cli sheets +cells-get --range A1 | lark-cli sheets +cells-set --spreadsheet-token doxcnGov42 --range A1",
    "lark-cli sheets +cells-get --spreadsheet-token doxcnGov42 --range $(lark-cli sheets +sheet-create --title T)",
    "bash -c 'lark-cli sheets +cells-set --spreadsheet-token doxcnGov42 --range A1 --values 1'",
])
def test_mixed_commands_and_marker_arguments_are_refused(cmd):
    assert _is_guarded_cli_command(cmd, GOVERNED) is True


@pytest.mark.parametrize("cmd", [
    "lark-cli drive permission.members auth --token doxcnGov42 --type docx --action edit",
    "lark-cli sheets +cells-set --help",
    "which lark-cli",
    "/home/u/.local/bin/lark-cli drive +list-comments --token doxcnGov42 --type docx",
    "lark-cli",
    # The verbs the shipped Feishu skills read with, and the identity options.
    "lark-cli slides +xml-get --presentation doxcnGov42",
    "lark-cli sheets +csv-get --spreadsheet-token doxcnGov42",
    "lark-cli drive +inspect --token doxcnGov42",
    "lark-cli drive +version-history --token doxcnGov42",
    "lark-cli wiki +node-list --space doxcnGov42",
    "lark-cli --profile p sheets +cells-get --spreadsheet-token doxcnGov42 --range A1",
    "lark-cli --as=bot docs +fetch --doc doxcnGov42",
    "lark-cli api GET /open-apis/docx/v1/documents/doxcnGov42",
    "lark-cli sheets +cells-get --params @query.json",
])
def test_reads_are_still_admitted_by_position(cmd):
    assert _is_guarded_cli_command(cmd, GOVERNED) is False


def _adopted(tmp_path, monkeypatch, count):
    """Persist ``count`` titled documents where the panel keeps them; return their ids."""
    from jiuwenswarm.clouddoc.providers import kinds as kinds_mod

    state = tmp_path / "clouddoc-state.json"
    docs = {f"d{i}": {"panel_meta": {"title": f"文档{i}"}} for i in range(count)}
    # The live file's top level IS the doc map (no wrapper) -- the shape that
    # slipped past the first version of adopted_titles. Assert on it directly.
    state.write_text(json.dumps(docs), encoding="utf-8")
    monkeypatch.setattr(kinds_mod, "get_clouddoc_state_path", lambda: state)
    return list(docs)


@pytest.mark.parametrize("cmd", [
    "lark-cli sheets +cells-set --spreadsheet-token $TOK --range A1",
    "lark-cli sheets +cells-set --params @body.json",
    "lark-cli api POST /open-apis/docx/v1/documents/doxcnGov42/blocks",
    "lark-cli --as bot sheets +cells-set --spreadsheet-token doxcnGov42 --range A1",
    # Only the identity options are skipped: an unknown one is not a shape we admit.
    "lark-cli --unknown x sheets +cells-get --spreadsheet-token doxcnGov42",
])
def test_a_write_whose_target_is_hidden_or_behind_an_option_is_refused(cmd):
    assert _is_guarded_cli_command(cmd, GOVERNED) is True


def test_nothing_is_refused_while_no_document_is_governed():
    assert _is_guarded_cli_command("lark-cli sheets +cells-set --params @body.json", frozenset()) is False


@pytest.mark.parametrize("cmd", [
    "echo x > /w/config/clouddoc-receipts.json",
    "rm clouddoc-watches.json",
    "sed -i s/a/b/ clouddoc-state.json",
    "lark-cli docs +fetch --doc doxcnOther -o clouddoc-receipts.json",
    "cp k.json /home/u/clouddoc-keys/k.json",
    "rm ~/.jiuwen/clouddoc_state.json",
    "python -c \"open('clouddoc-receipts.json','w')\"",
    # A reader that redirects or pipes is a writer.
    "cat new.json > /w/config/clouddoc-receipts.json",
    "cat new.json | tee clouddoc-watches.json",
])
def test_a_shell_command_cannot_change_co_scribes_own_files(cmd):
    assert _is_guarded_shell_write(cmd) is True


@pytest.mark.parametrize("cmd", [
    "cat /w/config/clouddoc-receipts.json",
    "tail -n 5 clouddoc-watches-audit.jsonl",
    "ls clouddoc-keys",
    "rm notes.md",
])
def test_reading_co_scribes_files_and_touching_others_pass(cmd):
    assert _is_guarded_shell_write(cmd) is False


@pytest.mark.parametrize("tool", ["mcp_exec_command", "bash"])
async def test_the_rail_refuses_a_shell_write_to_the_ledger(tool):
    ctx = _Ctx(tool, {"command": "echo {} > ~/.jiuwen/config/clouddoc-receipts.json"})
    await CloudDocFileGuardRail().before_tool_call(ctx)
    assert "CLOUDDOC_FILE_GUARDED" in ctx.inputs["tool_result"]


@pytest.mark.parametrize("tool,args,harmless", [
    ("apply_patch", {"patch": "*** Begin Patch\n*** Update File: config/clouddoc-watches.json\n"},
     {"patch": "*** Update File: src/app.py\n"}),
    ("code", {"code": "open('/w/config/clouddoc-receipts.json', 'w').write('{}')"},
     {"code": "print(open('notes.md').read())"}),
])
async def test_a_patch_or_script_naming_a_co_scribe_file_is_refused(tool, args, harmless):
    ctx = _Ctx(tool, args)
    await CloudDocFileGuardRail().before_tool_call(ctx)
    assert "CLOUDDOC_FILE_GUARDED" in ctx.inputs["tool_result"]
    ok = _Ctx(tool, harmless)
    await CloudDocFileGuardRail().before_tool_call(ok)
    assert ok.extra.get("_skip_tool") is None


def test_the_titles_note_names_the_adopted_documents_and_is_capped(tmp_path, monkeypatch):
    """The routing evidence: registered titles, capped, and nothing when none exist."""
    from jiuwenswarm.clouddoc.providers.kinds import adopted_titles_note

    ids = _adopted(tmp_path, monkeypatch, 14)
    note = adopted_titles_note(ids)
    assert "《文档0》" in note and "等 14 篇" in note
    assert "《文档13》" not in note  # capped at 12
    assert adopted_titles_note([]) == ""


def test_tool_cards_do_not_change_with_what_is_adopted(tmp_path, monkeypatch):
    """Tool schemas open the cached prefix, so adoption must not reach into them:
    two deployments that differ only in their documents present identical cards.
    """
    from jiuwenswarm.clouddoc.tools.toolkit import CloudDocToolkit

    ids = _adopted(tmp_path, monkeypatch, 3)

    class _P:
        kind = "fake"
        receipt_sink = None

        @staticmethod
        def parse_doc_ref(r):
            return r

        @staticmethod
        def doc_url(d, k=""):
            return d

    def cards(watched):
        kit = CloudDocToolkit(_P(), turn_address=lambda: "x", watched_docs=lambda: watched)
        found = []
        for t in kit.get_tools():
            found.append((t.card.name, t.card.description, json.dumps(t.card.input_params, sort_keys=True)))
        return found

    assert cards(ids) == cards([])
    assert not any("文档0" in description for _, description, _ in cards(ids))


class _Attachments:
    """The slice of the host's prompt-attachment manager the rail uses."""

    def __init__(self, session_id):
        self.session_id = session_id
        self.sections: dict[str, str] = {}

    def bind_context(self, ctx):
        return self

    async def add_section(self, section, content, kind, source, **_):
        self.sections[section] = content

    async def clear_section(self, section):
        return 1 if self.sections.pop(section, None) is not None else 0


def _enable_clouddoc(monkeypatch, documents):
    import jiuwenswarm.common.config as config_mod

    cfg = {"clouddoc": {"enabled": True, "connections": [
        {"provider": "google", "credentials_file": "/k/sa.json", "documents": list(documents)},
    ]}}
    monkeypatch.setattr(config_mod, "get_config", lambda: cfg)


@pytest.mark.asyncio
async def test_a_chat_turn_gets_the_titles_as_a_prompt_attachment(tmp_path, monkeypatch):
    ids = _adopted(tmp_path, monkeypatch, 2)
    _enable_clouddoc(monkeypatch, ids)
    manager = _Attachments("sess-chat")
    ctx = _NS(agent=_NS(prompt_attachment_manager=manager), inputs={}, extra={})

    await CloudDocFileGuardRail().before_invoke(ctx)
    assert "《文档0》" in manager.sections["clouddoc.adopted_titles"]

    # Nothing adopted any more: the note is withdrawn rather than left stale.
    _enable_clouddoc(monkeypatch, [])
    await CloudDocFileGuardRail().before_invoke(ctx)
    assert manager.sections == {}


@pytest.mark.asyncio
async def test_an_unattended_turn_gets_no_document_list(tmp_path, monkeypatch):
    """It is bound to one document; the others are none of its business."""
    ids = _adopted(tmp_path, monkeypatch, 2)
    _enable_clouddoc(monkeypatch, ids)
    manager = _Attachments("clouddoc_d0_1")
    ctx = _NS(agent=_NS(prompt_attachment_manager=manager), inputs={}, extra={})

    await CloudDocFileGuardRail().before_invoke(ctx)
    assert manager.sections == {}


@pytest.mark.asyncio
async def test_a_host_without_attachments_still_runs_the_turn():
    await CloudDocFileGuardRail().before_invoke(_NS(agent=_NS(), inputs={}, extra={}))


_WRITE = "lark-cli sheets +cells-set --spreadsheet-token doxcnGov42 --range A1 --values 1"


_READ = "lark-cli sheets +cells-get --spreadsheet-token doxcnGov42 --range A1"


@pytest.mark.asyncio
@pytest.mark.parametrize("tool,key", [
    ("mcp_exec_command", "command"),     # the host's cross-platform command tool
    ("create_terminal", "cmd"),          # the ACP terminal tool
    ("powershell", "command"),
    ("cmd", "command"),
])
async def test_the_registered_command_tools_are_guarded(tool, key):
    """The rail used to name a synthetic ``bash`` and miss the two tools the host
    registers, so the write below passed through both of them unchanged.
    """
    ctx = _Ctx(tool, {key: _WRITE})
    await CloudDocFileGuardRail().before_tool_call(ctx)
    assert ctx.extra.get("_skip_tool") is True
    assert "CLOUDDOC_CLI_GUARDED" in ctx.inputs["tool_result"]
    ok = _Ctx(tool, {key: _READ})
    await CloudDocFileGuardRail().before_tool_call(ok)
    assert ok.extra.get("_skip_tool") is None


def test_the_rail_covers_the_hosts_own_shell_classification():
    from jiuwenswarm.agents.harness.common.rails.permissions.tool_capabilities import (
        _SHELL_TOOLS as host_shell_tools,
    )

    assert set(host_shell_tools) <= _shell_tools()
    assert {"mcp_exec_command", "create_terminal"} <= _shell_tools()


@pytest.mark.parametrize("cmd", [
    "command lark-cli sheets +cells-set --spreadsheet-token doxcnGov42 --range A1 --values 1",   # ``command`` runs it
    "exec lark-cli sheets +cells-set --spreadsheet-token doxcnGov42 --range A1 --values 1",
    "env LARK_PROFILE=p lark-cli sheets +cells-set --spreadsheet-token doxcnGov42 --range A1 --values 1",
    "LARK_PROFILE=p lark-cli sheets +cells-set --spreadsheet-token doxcnGov42 --range A1 --values 1",
    "nohup lark-cli sheets +cells-set --spreadsheet-token doxcnGov42 --range A1 --values 1",
    "timeout 30 lark-cli sheets +cells-set --spreadsheet-token doxcnGov42 --range A1 --values 1",
    # An option the wrapper eats: not judged.
    "env -i lark-cli sheets +cells-get --spreadsheet-token doxcnGov42 --range A1",
])
def test_execution_wrappers_do_not_hide_a_write(cmd):
    assert _is_guarded_cli_command(cmd, GOVERNED) is True


@pytest.mark.parametrize("cmd", [
    "command -v lark-cli",
    "command -V lark-cli",
    "command lark-cli sheets +cells-get --range A1",
    "env LARK_PROFILE=p lark-cli drive +list-comments --token doxcnGov42 --type docx",
    "timeout 30 lark-cli sheets +cells-get --range A1",
])
def test_wrapped_reads_and_inspections_still_pass(cmd):
    assert _is_guarded_cli_command(cmd, GOVERNED) is False


@pytest.mark.asyncio
@pytest.mark.parametrize("cmd", [
    # Another document: the Feishu CLI skills and agents on this host write to
    # documents co-scribe never adopted, and no receipt was going to cover them.
    "lark-cli sheets +cells-set --spreadsheet-token shtcnOther7 --range A1 --values 1",
    "lark-cli docs +update --doc doxcnOther7 --command append --content x",
    # A new document names no governed one.
    "lark-cli sheets +sheet-create --title 周报",
    "lark-cli sheets +cells-get --range A1 | lark-cli sheets +cells-set --range A1",
])
async def test_a_write_to_a_document_co_scribe_does_not_govern_passes(cmd):
    ctx = _Ctx("bash", {"command": cmd})
    await CloudDocFileGuardRail().before_tool_call(ctx)
    assert ctx.extra.get("_skip_tool") is None


@pytest.mark.parametrize("cmd", [
    "lark-cli docs +update --doc https://x.feishu.cn/docx/doxcnGov42 --command append --content x",
    "lark-cli docs +update --doc=doxcnGov42 --command append --content x",
    "lark-cli api POST /open-apis/docx/v1/documents/doxcnGov42/blocks --data {}",
])
def test_a_governed_document_is_recognised_in_any_argument_shape(cmd):
    assert _is_guarded_cli_command(cmd, GOVERNED) is True


def _config(monkeypatch, section):
    import jiuwenswarm.common.config as config_mod

    monkeypatch.setattr(config_mod, "get_config", lambda: {"clouddoc": section})


def test_the_governed_set_is_every_connections_documents_as_tokens(monkeypatch):
    monkeypatch.undo()
    _config(monkeypatch, {"enabled": True, "connections": [
        {"credentials_file": "/k/a.json", "documents": ["https://x.feishu.cn/docx/doxcnA1"]},
        {"credentials_file": "/k/b.json", "documents": ["shtcnB2", ""]},
    ]})
    assert _governed_documents() == frozenset({"doxcnA1", "shtcnB2"})


def test_nothing_is_governed_while_the_feature_is_off(monkeypatch):
    monkeypatch.undo()
    _config(monkeypatch, {"enabled": False, "connections": [
        {"credentials_file": "/k/a.json", "documents": ["doxcnA1"]},
    ]})
    assert _governed_documents() == frozenset()


def test_an_unreadable_configuration_governs_nothing(monkeypatch):
    import jiuwenswarm.common.config as config_mod

    monkeypatch.undo()

    def broken():
        raise OSError("config.yaml unreadable")

    monkeypatch.setattr(config_mod, "get_config", broken)
    assert _governed_documents() == frozenset()


@pytest.mark.parametrize("cmd", [
    # Quotes and escapes the shell removes before the file is opened.
    "sed -i d ~/.jiuwenswarm/config/clouddoc-'receipts'.jsonl",
    'truncate -s0 /w/config/clouddoc-rec\\eipts.json',
    # Patterns the shell expands into the files.
    "rm ~/.jiuwenswarm/config/clouddoc-receipt?.json*",
    "rm -f /w/config/clouddoc-{receipts,watches}.json",
    "rm -rf /w/config/clouddoc-k*",
    "rm /w/config/clouddoc-*",
    # A reader on one side of an operator is not enough.
    "cat clouddoc-state.json || rm clouddoc-state.json",
])
def test_quoting_and_patterns_do_not_hide_a_write(cmd):
    assert _is_guarded_shell_write(cmd) is True


@pytest.mark.parametrize("cmd", [
    "cat /w/config/clouddoc-receipts.json | jq .",
    "tail -n 20 /w/config/clouddoc-watches-audit.jsonl 2>/dev/null",
    "cat $HOME/.jiuwenswarm/config/clouddoc-receipts.json",
    "grep doc ${HOME}/.jiuwenswarm/config/clouddoc-watches.json | wc -l",
    # A person's own files and patterns that cannot reach the machinery's.
    "rm clouddoc-notes.md",
    "rm notes*",
])
def test_piped_and_quieted_reads_still_pass(cmd):
    assert _is_guarded_shell_write(cmd) is False


@pytest.mark.parametrize("cmd", [
    "lark-cli sheets +cells-set --spreadsheet-token doxcn'Gov42' --range A1 --values 1",
    'lark-cli sheets +cells-set --spreadsheet-token doxcn""Gov42 --range A1 --values 1',
    "lark-cli sheets +cells-set --spreadsheet-token doxcnGov4\\2 --range A1 --values 1",
])
def test_quoting_does_not_hide_a_governed_document(cmd):
    assert _is_guarded_cli_command(cmd, GOVERNED) is True


@pytest.mark.parametrize("cmd", [
    'lark-cli im +messages-send --chat-id oc_1 --text "hi @alice"',
    "lark-cli calendar +event-create --summary sync --attendee @team",
])
def test_a_domain_without_documents_is_not_judged(cmd):
    assert _is_guarded_cli_command(cmd, GOVERNED) is False


def _cli_script(token):
    return f"import subprocess; subprocess.run(['lark-cli', 'sheets', '+cells-set', '--spreadsheet-token', '{token}'])"


@pytest.mark.parametrize("tool", ["code", "execute_code"])
async def test_a_script_cannot_drive_the_cli_at_a_governed_document(tool):
    ctx = _Ctx(tool, {"code": _cli_script("doxcnGov42")})
    await CloudDocFileGuardRail().before_tool_call(ctx)
    assert "CLOUDDOC_CLI_GUARDED" in ctx.inputs["tool_result"]

    # Another document is the platform skills' business, and a patch only writes the script.
    other = _Ctx(tool, {"code": _cli_script("shtcnOther7")})
    await CloudDocFileGuardRail().before_tool_call(other)
    assert other.extra.get("_skip_tool") is None
    patch = _Ctx("apply_patch", {"patch": "*** Update File: run.sh\n+lark-cli sheets +cells-set doxcnGov42\n"})
    await CloudDocFileGuardRail().before_tool_call(patch)
    assert patch.extra.get("_skip_tool") is None


@pytest.mark.parametrize("tool,args", [
    ("write_file", {"file_path": "/w/config/clouddoc-receipts.json", "content": "{}"}),
    ("bash", {"command": "rm /w/config/clouddoc-watches.json"}),
    ("apply_patch", {"patch": "*** Update File: config/clouddoc-state.json\n"}),
])
async def test_nothing_is_refused_while_the_feature_is_off(tool, args, monkeypatch):
    """Off means off: the rail touches no other capability, not even the files a
    previous co-scribe run left behind.
    """
    monkeypatch.setattr(file_guard, "_feature_on", lambda: False)
    ctx = _Ctx(tool, args)
    await CloudDocFileGuardRail().before_tool_call(ctx)
    assert ctx.extra.get("_skip_tool") is None


@pytest.mark.parametrize("section,on", [
    ({"enabled": True}, True),
    ({"enabled": False}, False),
    ("yes", False),
    (None, False),
])
def test_the_feature_switch_reads_the_clouddoc_section(monkeypatch, section, on):
    monkeypatch.undo()
    _config(monkeypatch, section)
    assert file_guard._feature_on() is on


@pytest.mark.parametrize("section", [
    "yes",
    {"enabled": True, "connections": [{"credentials_file": "/k/a.json", "documents": 5}]},
    {"enabled": True, "connections": [{"credentials_file": "/k/a.json", "documents": "doxcnGov42"}]},
    {"enabled": True, "connections": ["doxcnGov42"]},
])
def test_a_malformed_section_governs_nothing_and_raises_nothing(monkeypatch, section):
    monkeypatch.undo()
    _config(monkeypatch, section)
    assert _governed_documents() == frozenset()
    assert file_guard._adopted_titles_note() == ""


async def test_an_ordinary_command_does_not_read_the_configuration(monkeypatch):
    def unreadable():
        raise AssertionError("read the clouddoc configuration for a command without a platform CLI")

    monkeypatch.setattr(file_guard, "_governed_documents", unreadable)
    ctx = _Ctx("bash", {"command": "ls -la"})
    await CloudDocFileGuardRail().before_tool_call(ctx)
    assert ctx.extra.get("_skip_tool") is None
