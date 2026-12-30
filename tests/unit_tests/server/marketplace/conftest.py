# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Keep every AssetPublishAPI test off the developer or CI vault directory."""

import pytest


@pytest.fixture(autouse=True)
def isolated_vault(tmp_path, monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_SECURITY_GATEWAY_VAULT_DIR", str(tmp_path / "vault"))
