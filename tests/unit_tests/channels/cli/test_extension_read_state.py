# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Unit tests for extension CLI state validation."""

from __future__ import annotations

import pytest

from jiuwenswarm.channels.cli.extension import ClientError, read_state


def test_read_state_accepts_active_records_and_installed_paths() -> None:
    state = {
        "active": [{"package_id": "demo.pkg"}],
        "installed": ["/opt/extensions/demo.pkg"],
        "installed_packages": [],
    }

    assert read_state({"state": state}) is state


@pytest.mark.parametrize(
    "state",
    [
        {"active": [{"package_id": "demo.pkg"}], "installed": [1]},
        {"active": [{"package_id": "demo.pkg"}], "installed": [None]},
        {"active": ["not-a-dict"], "installed": []},
    ],
)
def test_read_state_rejects_invalid_element_types(state: dict) -> None:
    with pytest.raises(ClientError) as exc_info:
        read_state({"state": state})

    assert exc_info.value.code == "INVALID_RESPONSE"
