# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""The ``#login`` selection name separates a login model from its configured namesake."""

from __future__ import annotations

import pytest
from e2a.constants import E2A_MODEL_AUTH_PARAM_KEY

from jiuwenswarm.common.config_panel.config_set_handlers import parse_login_model_settings
from jiuwenswarm.common.login_model_name import (
    is_qualified_login_model_name,
    qualify_login_model_name,
    strip_login_model_suffix,
)
from jiuwenswarm.runtime.request import _restore_login_model_name

AUTH = {E2A_MODEL_AUTH_PARAM_KEY: {"credential_ref": "ref"}}


def test_qualifying_is_idempotent_and_reversible():
    assert qualify_login_model_name("glm-5") == "glm-5#login"
    assert qualify_login_model_name("glm-5#login") == "glm-5#login"
    assert strip_login_model_suffix("glm-5#login") == "glm-5"


@pytest.mark.parametrize("name", [None, "", "glm-5", "glm-5#0", "#login"])
def test_other_names_are_not_login_selections(name):
    assert is_qualified_login_model_name(name) is False


def test_context_window_is_saved_under_the_upstream_name():
    assert parse_login_model_settings({"glm-5#login": {"context_window": 128000}}) == {"glm-5": 128000}


def test_follow_up_turn_returns_to_the_login_model_the_session_chose():
    params = {"model_name": "glm-5", **AUTH}
    _restore_login_model_name(params, {"model": "glm-5#login"})
    assert params["model_name"] == "glm-5#login"


@pytest.mark.parametrize(
    "params,metadata",
    [
        ({"model_name": "glm-5"}, {"model": "glm-5#login"}),
        ({"model_name": "kimi", **AUTH}, {"model": "glm-5#login"}),
        ({"model_name": "glm-5", **AUTH}, {"model": "glm-5"}),
        ({"model_name": "glm-5", **AUTH}, {"model": "glm-5#login", "model_selection": {"type": "model", "id": "m"}}),
        ({"model_name": "glm-5", "model_selection": {"type": "model", "id": "m"}, **AUTH}, {"model": "glm-5#login"}),
        ({**AUTH}, {"model": "glm-5#login"}),
        ({"model_name": "glm-5", **AUTH}, None),
    ],
)
def test_other_turns_keep_the_model_they_asked_for(params, metadata):
    before = dict(params)
    _restore_login_model_name(params, metadata)
    assert params == before


@pytest.mark.parametrize(
    ("model_name", "has_login_auth", "expected"),
    [
        ("glm-5#login", False, True),
        ("kimi", True, True),
        ("kimi", False, False),
        ("glm-5", True, False),
        ("my-glm", True, False),
        ("glm-5#0", True, False),
        ("kimi#v2", True, False),
        ("", True, False),
        (None, True, False),
    ],
)
def test_selects_login_model(monkeypatch, model_name, has_login_auth, expected):
    """Login credentials alone do not make a configured model's name a login choice."""
    from jiuwenswarm.common import config

    entries = [
        {"model_client_config": {"model_name": "glm-5"}, "alias": "my-glm"},
        {"model_client_config": {"model_name": "kimi#v2"}},
    ]
    monkeypatch.setattr(config, "get_default_models", lambda _config=None: entries)

    assert config.selects_login_model(model_name, has_login_auth=has_login_auth) is expected
