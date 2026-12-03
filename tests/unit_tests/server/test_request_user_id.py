# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Unit tests for the request identity helper used by team/session metadata."""

from __future__ import annotations

from types import SimpleNamespace

from jiuwenswarm.server.handlers._shared import _request_user_id


def test_prefers_wire_metadata_over_params() -> None:
    request = SimpleNamespace(
        metadata={"user_id": "wire_user"},
        params={"user_id": "params_user"},
    )
    assert _request_user_id(request) == "wire_user"


def test_falls_back_to_params() -> None:
    request = SimpleNamespace(metadata={}, params={"user_id": "params_user"})
    assert _request_user_id(request) == "params_user"


def test_returns_none_when_absent() -> None:
    request = SimpleNamespace(metadata={}, params={})
    assert _request_user_id(request) is None


def test_ignores_non_mapping_metadata() -> None:
    request = SimpleNamespace(metadata=None, params={"user_id": "params_user"})
    assert _request_user_id(request) == "params_user"
