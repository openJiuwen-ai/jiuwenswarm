from types import SimpleNamespace

import pytest

from jiuwenswarm.extensions_v2.output_checkpoint import OutputBindings, subscription

PATTERN = {
    "channels": ["reasoning", "content"],
    "start_chars": 30000,
    "interval_chars": 2048,
    "history_chars": 20000,
}


def test_registration_is_not_authorization(monkeypatch):
    monkeypatch.delenv("JIUWEN_OUTPUT_CHECKPOINT_PACKAGES", raising=False)
    monkeypatch.delenv("JIUWEN_OUTPUT_CHECKPOINT_SESSIONS", raising=False)
    index = OutputBindings()
    index.manager = object()
    session = SimpleNamespace(get_session_id=lambda: "one")
    sub = subscription(PATTERN)
    index.entries["first"] = ("test", sub)
    assert not index.snapshot(session)[0]
    index.packages.add("test")
    index.sessions.add("two")
    assert not index.snapshot(session)[0]
    index.sessions.add("one")
    assert index.snapshot(session)[0] == (sub,)
    index.remove("first")
    assert sub.revoked.is_set()
    assert not index.snapshot(session)[0]
    assert subscription(PATTERN).key != sub.key


@pytest.mark.parametrize(
    "invalid",
    [
        {"subscription_id": "foreign"},
        {"channels": ["bad"]},
        {"max_continues": 3},
        {"history_chars": 0},
        {"interval_chars": True},
    ],
)
def test_reject_untrusted_declaration(invalid):
    with pytest.raises(ValueError):
        subscription({**PATTERN, **invalid})
