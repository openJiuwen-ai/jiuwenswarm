# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""A non-UTF-8 .env must fail the transaction with our own error (#7988)."""

from __future__ import annotations

from pathlib import Path

import pytest

from jiuwenswarm.common.config_persistence import MultimodalError, commit_multimodal


def test_gbk_env_reports_storage_failed_instead_of_a_bare_decode_error(tmp_path: Path) -> None:
    config_path = tmp_path / "config.yaml"
    config_path.write_text("a: 1\n", encoding="utf-8")
    # What Notepad's ANSI/GBK save produces for "KEY=中文".
    (tmp_path / ".env").write_bytes("KEY=中文\n".encode("gbk"))
    before = config_path.read_bytes()

    with pytest.raises(MultimodalError) as error:
        commit_multimodal(config_path, b"a: 2\n", {"X": "1"})

    assert error.value.code == "MM_STORAGE_FAILED"
    assert config_path.read_bytes() == before
