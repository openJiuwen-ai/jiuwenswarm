"""The adapter's co-scribe state: the snapshot outlives the binding window, the closed
set precedes every early return, and the toolkit reads the current session.

What happened in a live environment: reading the contextvar inside the binding window
is correct -- the closed-set strip from 49 tools to 4 proved it -- but by the time a
tool actually runs the context has changed, and reading it then yields nothing. The
symptom was the model receiving "missing doc_id" and abandoning the turn: the feature
failed silently while every offline test stayed green.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from jiuwenswarm.agents.harness.common.rails.permissions.policy_eval import (
    SCENE_APPROVAL_FINAL,
)
from jiuwenswarm.clouddoc.host import agent, permissions, turn
from jiuwenswarm.clouddoc.host.agent import CloudDocSessionTools
from jiuwenswarm.clouddoc.providers.base import CLOUDDOC_CHANNEL_ID
from jiuwenswarm.clouddoc.tools.cards import LocalFunction, ToolCard

DOC = "1AAAAAAAAAAAAAAAAAAAAA"


@pytest.fixture
def bind():
    state = {"ctx": (False, "web", None)}
    turn.set_request_context(lambda: state["ctx"])

    def _bind(*, channel_id="web", metadata=None, bound=True):
        state["ctx"] = (bound, channel_id, metadata)

    yield _bind
    turn.set_request_context(None)


@pytest.fixture
def config(monkeypatch):
    def _set(cfg):
        monkeypatch.setattr(agent, "deployment_config", lambda: cfg)

    return _set


class _Card:
    def __init__(self, name):
        self.name = name


class _StubAbilityManager:
    def __init__(self):
        self._items = []

    def list(self):
        return list(self._items)

    def add(self, card):
        self._items.append(card)

    def remove(self, name):
        removed = next((a for a in self._items if getattr(a, "name", "") == name), None)
        self._items = [a for a in self._items if getattr(a, "name", "") != name]
        return removed


class _StubInstance:
    def __init__(self, *names):
        self.ability_manager = _StubAbilityManager()
        for n in names:
            self.ability_manager.add(_Card(n))


class _Toolkit:
    def get_tools(self):
        return []


def _noop(tool):
    return None


def _kit(*tool_list):
    return SimpleNamespace(get_tools=lambda: list(tool_list))


def _ready(config, toolkit=None):
    """A session with the feature on and a toolkit already built."""
    config({"clouddoc": {"enabled": True}})
    tools = CloudDocSessionTools()
    tools.toolkit = toolkit or _Toolkit()
    return tools


def _Tool(name):
    return LocalFunction(card=ToolCard(id=name, name=name, description=name, input_params={}), func=lambda: None)


def test_the_authorization_survives_leaving_the_binding_window(bind, config):
    """Bind, refresh the snapshot, leave the binding window, read: an implementation
    that reads the contextvar gets an empty value at the last step.
    """
    tools = _ready(config)

    bind(channel_id=CLOUDDOC_CHANNEL_ID, metadata={"clouddoc": {"doc_id": DOC, "comment_id": "c1"}})
    tools.update(_StubInstance(), register=_noop)
    assert tools.turn == {"doc_id": DOC, "comment_id": "c1", "mode": None}

    bind(channel_id=CLOUDDOC_CHANNEL_ID, metadata=None, bound=False)
    assert turn.turn_doc_id() is None
    assert tools.turn["doc_id"] == DOC


def test_the_permission_decision_survives_leaving_the_binding_window(bind, config):
    """The same window that hid the doc_id from the tools hid the turn from the
    permission rail; the rail takes the same snapshot the tools take.
    """
    tools = _ready(config)

    bind(
        channel_id=CLOUDDOC_CHANNEL_ID,
        metadata={"clouddoc": {"doc_id": DOC, "comment_id": "c1", "mode": "apply_scoped"}},
    )
    tools.update(_StubInstance(), register=_noop)
    bind(channel_id=CLOUDDOC_CHANNEL_ID, metadata=None, bound=False)
    assert turn.is_unattended_turn() is False

    verdict = permissions.unattended_scene("clouddoc_apply_for_comment", tools.turn_snapshot)
    assert verdict == ("approve", SCENE_APPROVAL_FINAL)
    assert permissions.unattended_scene("bash", tools.turn_snapshot)[0] == "reject"
    # And the shape of the bug: with no snapshot there is nothing to decide from.
    assert permissions.unattended_scene("clouddoc_apply_for_comment", None) is None


def test_a_chat_turn_leaves_the_snapshot_empty(bind, config):
    """An empty dict means unbound. Expressing unbound as {"doc_id": None} would make it
    indistinguishable from bound with an empty value.
    """
    tools = _ready(config)
    bind(channel_id="web", metadata={})
    tools.update(_StubInstance(), register=_noop)
    assert tools.turn == {}
    assert tools.turn_snapshot() is None


def test_a_chat_turn_after_an_unattended_one_drops_its_authority(bind, config):
    """The adapter is reused across requests: the snapshot a document turn set must
    not survive into the next chat turn on the same object.
    """
    tools = _ready(config)
    bind(
        channel_id=CLOUDDOC_CHANNEL_ID,
        metadata={"clouddoc": {"doc_id": DOC, "comment_id": "c1", "mode": "apply_scoped"}},
    )
    tools.update(_StubInstance(), register=_noop)
    assert tools.turn_snapshot() is not None

    bind(channel_id="web", metadata={})
    tools.update(_StubInstance(), register=_noop)
    assert tools.turn_snapshot() is None
    assert tools.progress == {}


def test_an_update_without_an_instance_still_drops_the_previous_turn(bind, config):
    config({"clouddoc": {"enabled": True}})
    tools = CloudDocSessionTools()
    tools.turn = {"doc_id": "previous", "comment_id": "old", "mode": "apply_scoped"}
    bind(channel_id="web", metadata={})
    tools.update(None, register=_noop)
    assert tools.turn_snapshot() is None


def test_turning_the_feature_off_takes_back_the_registered_tools(bind, config):
    config({"clouddoc": {"enabled": False}})
    tools = CloudDocSessionTools()
    tools.toolkit = _Toolkit()
    instance = _StubInstance("bash", "clouddoc_read", "clouddoc_batch_edit")
    bind(channel_id="web", metadata={})
    tools.update(instance, register=_noop)
    assert [a.name for a in instance.ability_manager.list()] == ["bash"]
    assert tools.toolkit is None


def test_the_closed_set_precedes_every_early_return(bind, config):
    """Feature disabled, credentials missing: each path used to return before stripping,
    so an unattended turn ran with the full default tool set, bash included.
    """
    for cfg in (
        {},
        {"clouddoc": {"enabled": False}},
        {"clouddoc": {"enabled": True, "credentials_file": ""}},
    ):
        config(cfg)
        tools = CloudDocSessionTools()
        instance = _StubInstance("bash", "read_file", "write_file", "code")
        bind(channel_id=CLOUDDOC_CHANNEL_ID, metadata={"clouddoc": {"doc_id": DOC, "comment_id": "c1"}})
        tools.update(instance, register=_noop)
        left = [a.name for a in instance.ability_manager.list()]
        assert left == [], f"config {cfg} left dangerous tools behind: {left}"


def test_a_stale_authorization_is_not_reused_when_construction_fails(bind, config):
    config({"clouddoc": {"enabled": False}})
    tools = CloudDocSessionTools()
    tools.turn = {"doc_id": "previous", "comment_id": "old"}
    bind(channel_id=CLOUDDOC_CHANNEL_ID, metadata={"clouddoc": {"doc_id": DOC, "comment_id": "c1"}})
    tools.update(_StubInstance(), register=_noop)
    assert tools.turn["doc_id"] == DOC


def test_the_strip_keeps_only_the_turns_family(bind, config):
    config({"clouddoc": {"enabled": False}})
    tools = CloudDocSessionTools()
    instance = _StubInstance("bash", "clouddoc_read", "clouddoc_edit", "clouddoc_reply_comment")
    bind(channel_id=CLOUDDOC_CHANNEL_ID, metadata={"clouddoc": {"doc_id": DOC, "mode": "apply_scoped"}})
    tools.update(instance, register=_noop)
    assert sorted(a.name for a in instance.ability_manager.list()) == [
        "clouddoc_read",
        "clouddoc_reply_comment",
    ]


def test_the_toolkit_reads_the_session_of_the_current_turn(bind, config):
    """The toolkit is built once and reused; the session it reads must not be. The
    current session is recorded on every call, and the reader resolves it at call
    time rather than at construction.
    """
    config({"clouddoc": {"enabled": False}})
    tools = CloudDocSessionTools()
    tools.toolkit = _Toolkit()
    bind(channel_id="web", metadata={})
    tools.update(_StubInstance(), "session-A", register=_noop)
    tools.update(_StubInstance(), "session-B", register=_noop)
    assert tools.session_id == "session-B"

    import inspect

    src = inspect.getsource(CloudDocSessionTools._build_toolkit)
    assert "user_text=lambda: user_text(self.session_id)" in src


def test_registration_skips_tools_the_instance_already_has(bind, config):
    tools = _ready(config, _kit(_Tool("clouddoc_read"), _Tool("clouddoc_edit")))
    instance = _StubInstance("clouddoc_read")
    seen = []
    bind(channel_id="web", metadata={})
    tools.update(instance, register=seen.append)
    assert [t.card.name for t in seen] == ["clouddoc_edit"]
    assert sorted(a.name for a in instance.ability_manager.list()) == ["clouddoc_edit", "clouddoc_read"]


def test_an_unattended_turn_registers_only_the_closed_set(bind, config):
    tools = _ready(config, _kit(_Tool("clouddoc_read"), _Tool("clouddoc_edit"), _Tool("clouddoc_reply_comment")))
    tools.toolkit_doc = DOC
    instance = _StubInstance("bash")
    bind(channel_id=CLOUDDOC_CHANNEL_ID, metadata={"clouddoc": {"doc_id": DOC, "mode": "apply_scoped"}})
    tools.update(instance, register=_noop)
    assert sorted(a.name for a in instance.ability_manager.list()) == [
        "clouddoc_read",
        "clouddoc_reply_comment",
    ]


# ------------------------------------------------------------------ identity helpers

SPECS = [
    {"credentials_file": "/k/first.json", "documents": ["1AAAABBBBCCCC"]},
    {"credentials_file": "/k/second.json", "documents": [
        "1AAAABBBBCCCCD", "https://acme.feishu.cn/docx/FsTok1?from=x",
    ]},
]


@pytest.mark.parametrize("turn_doc,expected", [
    ("1AAAABBBBCCCC", "/k/first.json"),
    ("1AAAABBBBCCCCD", "/k/second.json"),      # one character longer: the other connection
    ("1AAAABBBBCCC", "/k/first.json"),         # a prefix of a listed id: nobody's; the default
    ("FsTok1", "/k/second.json"),              # listed as a link, compared as its token
    ("https://acme.feishu.cn/docx/FsTok1?from=x", "/k/second.json"),
    ("https://acme.feishu.cn/docx/FsTok1", "/k/second.json"),
    ("https://docs.google.com/document/d/1AAAABBBBCCCC/edit", "/k/first.json"),
    ("FsTok10", "/k/first.json"),
    (None, "/k/first.json"),
    ("", "/k/first.json"),
])
def test_credentials_follow_the_exact_document_id(turn_doc, expected):
    assert agent.credentials_for_turn(SPECS, turn_doc) == expected


def test_self_address_reads_either_vendors_key(tmp_path):
    g = tmp_path / "g.json"
    g.write_text(json.dumps({"type": "service_account", "client_email": "sa@x.iam"}))
    f = tmp_path / "f.json"
    f.write_text(json.dumps({"app_id": "cli_x", "app_secret": "s", "bot_open_id": "ou_bot"}))
    assert agent.self_address(str(g)) == "sa@x.iam"
    assert agent.self_address(str(f)) == "ou_bot"
    assert agent.self_address(str(tmp_path / "nope.json")) == ""


def test_user_text_reads_the_persons_words_and_the_ask_user_answer(tmp_path, monkeypatch):
    from jiuwenswarm.common import paths as utils

    monkeypatch.setattr(utils, "get_agent_sessions_dir", lambda: tmp_path)
    session = tmp_path / "s1"
    session.mkdir()
    lines = [
        {"role": "user", "content": "open the Q3 plan"},
        {"role": "assistant", "content": "which one?"},
        {"role": "assistant", "tool_name": "ask_user", "result": "the launch note"},
        {"role": "user", "content": [{"type": "text", "text": "and the deck"}, {"type": "image"}]},
    ]
    (session / "history.jsonl").write_text("\n".join(json.dumps(x) for x in lines) + "\n{torn")
    assert agent.user_text("s1") == "open the Q3 plan\nthe launch note\nand the deck"
    assert agent.user_text("missing") == ""
    assert agent.user_text(None) == ""


def _capture_toolkit(monkeypatch):
    """Swap the provider factory and the toolkit for recorders; return the record."""
    from jiuwenswarm.clouddoc.providers import factory
    from jiuwenswarm.clouddoc.tools import toolkit as toolkit_mod

    seen: dict = {}

    class _Provider:
        receipt_sink = None

    def build(credentials_file, **kwargs):
        seen["credentials_file"] = credentials_file
        seen["roster"] = kwargs.get("agent_roster")
        return _Provider()

    def kit(provider, **kwargs):
        seen["provider"] = provider
        seen.update(kwargs)
        return SimpleNamespace(get_tools=list)

    monkeypatch.setattr(factory, "build_provider", build)
    monkeypatch.setattr(toolkit_mod, "CloudDocToolkit", kit)
    return seen


def test_an_unattended_toolkit_is_built_from_the_configuration(monkeypatch, tmp_path):
    seen = _capture_toolkit(monkeypatch)
    tools = CloudDocSessionTools()
    tools.turn = {"doc_id": "doc-b", "comment_id": "c1", "mode": "apply_scoped"}
    cfg = {
        "connections": [
            {"credentials_file": "/k/a.json", "documents": ["doc-a"]},
            {"credentials_file": "/k/b.json", "documents": ["doc-b"]},
        ],
        "agent_roster": ["ou_other"],
        "rail": {"max_edits": 3},
        "mode": "Recorded ",
        "workmode_file": str(tmp_path / "wm.md"),
    }
    assert tools._build_toolkit(cfg) is not None
    # The connection that lists the turn's document, not the first one.
    assert seen["credentials_file"] == "/k/b.json"
    assert seen["roster"] == ("ou_other",)
    assert seen["harness_mode"] == "recorded"
    assert seen["rail_overrides"] == {"max_edits": 3}
    assert seen["workmode_file"] == str(tmp_path / "wm.md")
    # The conventions marker is fixed, and so is the template language it picks.
    assert seen["workmode_prefer_zh"] is True
    # The bindings read the snapshot at call time, not at construction.
    tools.turn = {"doc_id": "doc-c", "comment_id": "c9", "mode": "apply_scoped"}
    assert seen["turn_doc_id"]() == "doc-c"
    assert seen["turn_comment_id"]() == "c9"
    assert seen["turn_mode"]() == "apply_scoped"


def test_an_unknown_harness_mode_falls_back_to_mandate(monkeypatch):
    seen = _capture_toolkit(monkeypatch)
    tools = CloudDocSessionTools()
    tools.turn = {"doc_id": "doc-a", "comment_id": "c1", "mode": "apply_scoped"}
    cfg = {"connections": [{"credentials_file": "/k/a.json", "documents": ["doc-a"]}], "mode": "bare"}
    tools._build_toolkit(cfg)
    assert seen["harness_mode"] == "mandate"


def test_no_connection_builds_no_toolkit(monkeypatch):
    _capture_toolkit(monkeypatch)
    assert CloudDocSessionTools()._build_toolkit({"connections": []}) is None


class _BusyInstance(_StubInstance):
    """A session whose agent loop is still running a round."""

    def __init__(self, *names):
        super().__init__(*names)
        self.active_round = object()


def _bind_unattended(bind, comment_id="c1"):
    bind(
        channel_id=CLOUDDOC_CHANNEL_ID,
        metadata={"clouddoc": {"doc_id": DOC, "comment_id": comment_id, "mode": "apply_scoped"}},
    )


def test_a_chat_request_into_a_running_unattended_turn_does_not_widen_it(bind, config):
    """A steer or follow-up arrives while the unattended loop is still running; emptying
    the snapshot then would let the rest of that loop run unconfined.
    """
    tools = _ready(config)
    busy = _BusyInstance()
    _bind_unattended(bind)
    tools.update(busy, register=_noop)

    bind(channel_id="web", metadata={})
    tools.update(busy, register=_noop)
    assert tools.turn_snapshot() == {"doc_id": DOC, "comment_id": "c1", "mode": "apply_scoped"}
    assert permissions.unattended_scene("bash", tools.turn_snapshot)[0] == "reject"


def test_a_second_comment_does_not_move_a_running_turn(bind, config):
    """Turn A is still running when comment B is dispatched to the same session: A's
    remaining writes must stay checked against A's comment.
    """
    tools = _ready(config)
    busy = _BusyInstance()
    _bind_unattended(bind, "cA")
    tools.update(busy, register=_noop)
    _bind_unattended(bind, "cB")
    tools.update(busy, register=_noop)
    assert tools.turn["comment_id"] == "cA"


def test_an_idle_session_takes_the_next_requests_snapshot(bind, config):
    """Once the loop has ended, the next request sets the snapshot as usual."""
    tools = _ready(config)
    instance = _StubInstance()
    instance.active_round = None
    _bind_unattended(bind, "cA")
    tools.update(instance, register=_noop)
    _bind_unattended(bind, "cB")
    tools.update(instance, register=_noop)
    assert tools.turn["comment_id"] == "cB"


def test_a_malformed_section_does_not_stop_the_request(bind, config):
    """``clouddoc: true`` in a hand-edited config must not fail every request."""
    config({"clouddoc": True})
    tools = CloudDocSessionTools()
    bind(channel_id="web", metadata={})
    tools.update(_StubInstance(), register=_noop)
    assert tools.toolkit is None


def test_a_failing_registration_does_not_stop_the_request(bind, config):
    """A toolkit that raises leaves the turn without co-scribe tools, not without a turn."""

    class _Broken:
        def get_tools(self):
            raise RuntimeError("cards unavailable")

    config({"clouddoc": {"enabled": True}})
    tools = CloudDocSessionTools()
    tools.toolkit = _Broken()
    bind(channel_id="web", metadata={})
    tools.update(_StubInstance(), register=_noop)
    assert tools.turn_snapshot() is None


def test_withdrawing_releases_the_registrations(bind, config, monkeypatch):
    """Taking the tools back must also release what was registered for them."""
    monkeypatch.setattr("jiuwenswarm.clouddoc.host.bridge.to_openjiuwen", lambda tools: tools)

    released = []
    tools = _ready(config, _kit(_Tool("clouddoc_read")))
    instance = _StubInstance()
    bind(channel_id="web", metadata={})
    tools.update(instance, register=_noop, unregister=released.extend)
    config({"clouddoc": {"enabled": False}})
    tools.update(instance, register=_noop, unregister=released.extend)
    assert [t.card.name for t in released] == ["clouddoc_read"]
    assert tools.registered == []


def test_a_chat_turn_after_an_unattended_one_gets_the_base_tools_back(bind, config):
    """The base tools are registered once, when the agent is created; nothing else puts
    back what the closed set took.
    """
    config({"clouddoc": {"enabled": False}})
    tools = CloudDocSessionTools()
    instance = _StubInstance("bash", "read_file", "clouddoc_batch_edit")
    _bind_unattended(bind, "cA")
    tools.update(instance, register=_noop)
    # The adapter re-adds its per-request tools before every update.
    instance.ability_manager.add(_Card("bash"))
    _bind_unattended(bind, "cB")
    tools.update(instance, register=_noop)
    assert instance.ability_manager.list() == []

    bind(channel_id="web", metadata={})
    tools.update(instance, register=_noop)
    # Once each, and without the co-scribe card: registering that is _register's job.
    assert [a.name for a in instance.ability_manager.list()] == ["bash", "read_file"]
    assert tools.stripped == []


def test_the_toolkit_follows_the_kind_of_turn(bind, config, monkeypatch):
    """A chat turn's toolkit is routed over every connection and an unattended turn's
    holds the document's own provider; neither may serve the other.
    """
    config({"clouddoc": {"enabled": True}})
    tools = CloudDocSessionTools()
    built = []

    def build(cfg):
        built.append(tools.turn.get("doc_id"))
        return _Toolkit()

    monkeypatch.setattr(tools, "_build_toolkit", build)
    instance = _StubInstance()
    bind(channel_id="web", metadata={})
    tools.update(instance, register=_noop)
    _bind_unattended(bind, "cA")
    tools.update(instance, register=_noop)
    _bind_unattended(bind, "cB")
    tools.update(instance, register=_noop)
    bind(channel_id="web", metadata={})
    tools.update(instance, register=_noop)
    assert built == [None, DOC, None]


def test_tools_added_after_the_refresh_are_closed_off(bind, config):
    """The code adapter adds user_todos and the memory step re-adds its write tools
    after the co-scribe refresh; the closing strip takes them back on an unattended
    turn and leaves a chat turn alone.
    """
    config({"clouddoc": {"enabled": False}})
    tools = CloudDocSessionTools()
    instance = _StubInstance("bash")
    _bind_unattended(bind)
    tools.update(instance, register=_noop)
    instance.ability_manager.add(_Card("user_todos"))
    instance.ability_manager.add(_Card("clouddoc_read"))
    tools.enforce_closed_set(instance)
    assert [a.name for a in instance.ability_manager.list()] == ["clouddoc_read"]

    bind(channel_id="web", metadata={})
    tools.update(instance, register=_noop)
    instance.ability_manager.add(_Card("write_memory"))
    tools.enforce_closed_set(instance)
    assert sorted(a.name for a in instance.ability_manager.list()) == [
        "bash", "clouddoc_read", "user_todos", "write_memory",
    ]
