# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""启动预热阶段 0.6（技能索引）与 SkillUseRail 刷新间隔默认值。"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from jiuwenswarm.server.runtime import prewarm
from jiuwenswarm.server.runtime.skill import skill_manager


def test_skill_index_warmup_reads_registered_dirs(monkeypatch, tmp_path):
    seen = []
    from openjiuwen.harness.rails.skills import skill_use_rail

    from jiuwenswarm.common import utils

    monkeypatch.setattr(skill_use_rail, "warmup_process_skill_index", lambda dirs: seen.append(dirs))
    monkeypatch.setattr(utils, "resolve_agent_registered_skill_dirs", lambda: [Path(tmp_path)])

    prewarm._warm_skill_index_sync()

    assert seen == [[str(tmp_path)]]


@pytest.mark.asyncio
async def test_skill_index_warmup_failure_is_only_logged(monkeypatch):
    def boom():
        raise OSError("disk gone")

    monkeypatch.setattr(prewarm, "_warm_skill_index_sync", boom)
    monkeypatch.setattr(prewarm, "_skill_index_warmup_task", None)

    prewarm.warmup_skill_index_in_background()
    await asyncio.wait_for(prewarm._skill_index_warmup_task, timeout=5)

    assert prewarm._skill_index_warmup_task.exception() is None


def test_skill_refresh_defaults_do_not_override_explicit_env(monkeypatch):
    monkeypatch.setenv("SKILL_REFRESH_TTL_SECONDS", "0")

    skill_manager.apply_skill_refresh_env_defaults()

    import os

    assert os.environ["SKILL_REFRESH_TTL_SECONDS"] == "0"


def test_skill_refresh_defaults_fill_missing_env(monkeypatch):
    monkeypatch.delenv("SKILL_REFRESH_TTL_SECONDS", raising=False)

    skill_manager.apply_skill_refresh_env_defaults()

    import os

    assert os.environ["SKILL_REFRESH_TTL_SECONDS"] == "30"
