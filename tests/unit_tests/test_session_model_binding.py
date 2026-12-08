# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""An inherited model name follows the default; only explicit picks bind."""

from jiuwenswarm.server.runtime.session.session_metadata import model_binding_is_explicit


def test_only_explicit_source_is_a_binding():
    assert model_binding_is_explicit({"model": "m", "model_source": "explicit"}) is True
    assert model_binding_is_explicit({"model": "m", "model_source": "default"}) is False
    assert model_binding_is_explicit({"model": "m"}) is False
    assert model_binding_is_explicit(None) is False


def test_inherited_model_is_not_restored_as_a_request(monkeypatch):
    from jiuwenswarm.server.runtime.session import session_metadata
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

    monkeypatch.setattr(session_metadata, "get_session_metadata",
                        lambda *args, **kwargs: {"model": "old-default", "model_source": "default"})
    assert JiuWenSwarmDeepAdapter._session_stored_model_name("sid") == ""

    monkeypatch.setattr(session_metadata, "get_session_metadata",
                        lambda *args, **kwargs: {"model": "chosen", "model_source": "explicit"})
    assert JiuWenSwarmDeepAdapter._session_stored_model_name("sid") == "chosen"
