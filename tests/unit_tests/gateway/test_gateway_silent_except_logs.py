# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Silent except blocks in gateway core must leave an observable debug log."""

from __future__ import annotations

from jiuwenswarm.gateway import leader_election
from jiuwenswarm.gateway.routing import http_agent_client, session_storage


class _CaptureLogger:
    def __init__(self) -> None:
        self.messages: list[str] = []

    def debug(self, msg, *args, **kwargs) -> None:
        self.messages.append(msg % args if args else msg)

    warning = debug
    info = debug
    exception = debug


def test_leader_election_instance_id_logs_debug_on_config_error(monkeypatch):
    capture = _CaptureLogger()
    monkeypatch.setattr(leader_election, "logger", capture)

    def _boom():
        raise RuntimeError("bad config")

    monkeypatch.setattr(leader_election, "get_config", _boom)
    monkeypatch.setenv("JIUWENCLAW_ID", "from-env")
    assert leader_election.LeaderElection._get_default_instance_id() == "from-env"
    assert any(
        "leader_election._get_default_instance_id ignored Exception: RuntimeError" in msg
        for msg in capture.messages
    )


def test_response_json_logs_debug_on_non_json(monkeypatch):
    capture = _CaptureLogger()
    monkeypatch.setattr(http_agent_client, "logger", capture)

    class _BadResponse:
        status_code = 502

        def json(self):
            raise ValueError("not json")

    out = http_agent_client._response_json(_BadResponse(), request_id="r1")
    assert out["ok"] is False
    assert out["error"]["code"] == "HTTP_ERROR"
    assert any(
        "http_agent_client._response_json ignored Exception: ValueError" in msg
        for msg in capture.messages
    )


def test_session_storage_claw_id_logs_debug_on_config_error(monkeypatch):
    capture = _CaptureLogger()
    monkeypatch.setattr(session_storage, "logger", capture)

    def _boom():
        raise RuntimeError("bad config")

    monkeypatch.setattr("jiuwenswarm.common.config.get_config", _boom)
    monkeypatch.setenv("JIUWENCLAW_ID", "from-env")
    assert session_storage.RedisSessionStorage._get_claw_id() == "from-env"
    assert any(
        "session_storage._get_claw_id ignored Exception: RuntimeError" in msg
        for msg in capture.messages
    )
