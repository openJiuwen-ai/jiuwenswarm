# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""A2UI client-event language follows the turn envelope decision."""

import json

import pytest

from jiuwenswarm.server.runtime.agent_adapter.user_turn import UserTurn

_EVENT = {
    "type": "a2ui.client_event",
    "userAction": {"context": {"value": "ok"}},
}


def _payload(prompt: str) -> dict:
    return json.loads(prompt[prompt.index('{"'):])


def _turn(language: str, envelope: str | None) -> UserTurn:
    return UserTurn(
        text=_EVENT,
        channel="web",
        language=language,
        files={},
        envelope_response_language=envelope,
    )


@pytest.fixture(autouse=True)
def _enable_a2ui(monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_A2UI_ENABLED", "true")


@pytest.mark.parametrize("language, envelope", [("en", "zh"), ("zh", "en")])
def test_a2ui_payload_uses_explicit_envelope_language(language, envelope):
    payload = _payload(_turn(language, envelope).render())

    assert payload["preferred_response_language"] == envelope


@pytest.mark.parametrize("language", ["zh", "en"])
def test_a2ui_payload_keeps_framework_language_for_auto_envelope(language):
    payload = _payload(_turn(language, "auto").render())

    assert payload["preferred_response_language"] == language
