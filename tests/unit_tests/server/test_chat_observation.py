import logging
from types import SimpleNamespace

from jiuwenswarm.server.worker import execution_support as support


def test_first_nonempty_delta_and_first_tool_are_request_local(monkeypatch, caplog):
    ticks = iter([1, 1.125, 1.250, 1.500, 2, 2.25])
    monkeypatch.setattr(support, "time", SimpleNamespace(monotonic=lambda: next(ticks)))
    timing = support._ChatTiming()
    for kind, text in [
        ("llm_call_start", ""),
        ("delta", ""),
        ("tool_call", ""),
        ("delta", "sample"),
        ("tool_call", ""),
        ("final", "sample"),
    ]:
        timing.observe(SimpleNamespace(event_type="chat." + kind, payload={"content": text}))
    with caplog.at_level(logging.INFO, logger=support.__name__):
        timing.finish("sample-request", 6)
    assert timing.first == {"model_start": 125, "tool_start": 250, "text": 500}
    assert "elapsed_ms=1000.0 chunks=6" in caplog.text
    assert "content" not in caplog.text
    assert not support._ChatTiming().first
