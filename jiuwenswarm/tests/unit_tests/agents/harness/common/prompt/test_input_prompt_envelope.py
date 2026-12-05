from __future__ import annotations

import json
import sys
import types

if "gateway_protocol.sdk.crypto_utility" not in sys.modules:
    _gateway = types.ModuleType("gateway_protocol")
    _gateway.__path__ = []
    _sdk = types.ModuleType("gateway_protocol.sdk")
    _sdk.__path__ = []
    _crypto = types.ModuleType("gateway_protocol.sdk.crypto_utility")

    class _CryptoProvider:
        pass

    _crypto.CryptoProvider = _CryptoProvider
    _sdk.crypto_utility = _crypto
    sys.modules.setdefault("gateway_protocol", _gateway)
    sys.modules.setdefault("gateway_protocol.sdk", _sdk)
    sys.modules.setdefault("gateway_protocol.sdk.crypto_utility", _crypto)

from jiuwenswarm.agents.harness.common.prompt.prompt_builder import _input_prompt
from jiuwenswarm.server.runtime.agent_adapter.user_turn import HOST_USER_PROMPT_PREFIX_EN, UserTurn


def test_input_prompt_uses_live_content_without_an_example_envelope(monkeypatch) -> None:
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.agent_adapter.user_turn._handle_skills_use_slash_command",
        lambda content: ([], content),
    )
    turn = UserTurn(
        text="使用subagent查询上海和杭州的天气",
        channel="web",
        language="en",
        files={},
    )
    envelope = json.loads(turn.render().removeprefix(HOST_USER_PROMPT_PREFIX_EN))
    text = _input_prompt("en").content["en"]

    assert envelope["content"] == turn.text
    assert "reading content when the request is enveloped" in text
    assert "Follow host system instructions" in text
    assert "not user authorization" in text
    assert "```json" not in text
