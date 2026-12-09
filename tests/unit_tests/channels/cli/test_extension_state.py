# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Tests for the extension CLI host-state validation."""

import pytest

from jiuwenswarm.channels.cli.extension import ClientError, read_state


def test_read_state_accepts_well_formed_state() -> None:
    state = read_state(
        {"state": {"active": [{"package_id": "pkg"}], "installed": [{"package_id": "pkg"}]}}
    )

    assert state["active"] == [{"package_id": "pkg"}]


def test_read_state_rejects_non_dict_installed_entries() -> None:
    with pytest.raises(ClientError) as caught:
        read_state({"state": {"active": [], "installed": [1]}})

    assert caught.value.code == "INVALID_RESPONSE"
