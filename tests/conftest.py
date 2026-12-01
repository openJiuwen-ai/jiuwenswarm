# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Pytest configuration and shared fixtures."""

import logging
import os
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Generator

import pytest


@pytest.fixture
def isolated_enterprise_plane(monkeypatch: pytest.MonkeyPatch) -> None:
    """Give edition-switching request tests their own lazy plane and tenant pool."""
    from jiuwenswarm.enterprise import plane
    from jiuwenswarm.enterprise.tenant.tenant_agent_pool import TenantAgentPool

    monkeypatch.setattr(plane, "_PLANE", None)
    monkeypatch.setattr(plane, "_BUILD_ATTEMPTED", False)
    monkeypatch.setattr(TenantAgentPool, "_instance", None)


# Both Swarm and the extracted Gateway resolve configuration at import time.
# Collection happens before fixtures, so install a private home before importing either.
_collection_home = tempfile.TemporaryDirectory(prefix="jiuwenswarm-test-home-")
_test_environment = pytest.MonkeyPatch()
_home = Path(_collection_home.name)
_data = _home / ".jiuwenswarm"
_config = _data / "config"
_config.mkdir(parents=True)
shutil.copyfile(Path(__file__).resolve().parents[1] / "jiuwenswarm/resources/config.yaml", _config / "config.yaml")
for _name, _value in {
    "HOME": _home, "USERPROFILE": _home, "JIUWENSWARM_HOME": _home,
    "JIUWENSWARM_DATA_DIR": _data, "JIUWENSWARM_CONFIG_DIR": _config,
    "XDG_CONFIG_HOME": _home / ".config", "XDG_DATA_HOME": _home / ".local/share",
}.items():
    _test_environment.setenv(_name, str(_value))


def pytest_unconfigure(config):
    # Windows cannot remove the private collection home while its log is open.
    loggers = [logging.getLogger()]
    loggers.extend(
        logger for logger in logging.Logger.manager.loggerDict.values()
        if isinstance(logger, logging.Logger)
    )
    for logger in loggers:
        for handler in list(logger.handlers):
            if not isinstance(handler, logging.FileHandler):
                continue
            if Path(handler.baseFilename).resolve().is_relative_to(_home.resolve()):
                logger.removeHandler(handler)
                handler.close()
    _test_environment.undo()
    _collection_home.cleanup()


@pytest.fixture(autouse=True)
def _jiuwenswarm_logs_reach_caplog(request: pytest.FixtureRequest) -> Generator[None, None, None]:
    """Let ``caplog`` see records from the ``jiuwenswarm`` logger tree.

    ``jiuwenswarm.common.utils`` calls ``setup_logger()`` at import time, which sets
    ``propagate = False`` on the ``jiuwenswarm`` logger and attaches its own handlers.
    ``caplog`` installs its handler on the *root* logger, so nothing ever reaches it
    and every ``caplog.records`` assertion sees an empty list — the warning is emitted
    and visible on stderr, yet the test fails.

    A test asserting on what was warned about should not be hostage to how the
    deployment configures logging, so propagation is restored for the duration of the
    test and put back afterwards.

    Only for tests that actually use ``caplog``. Propagation also feeds pytest's
    live-log handler, which suspends and resumes global capture around each record
    and thereby reinstalls pytest's own ``sys.stderr`` over one a test has replaced --
    a test that swaps stdio and never asks for ``caplog`` must not pay for this.
    """
    if "caplog" not in request.fixturenames:
        yield
        return
    logger = logging.getLogger("jiuwenswarm")
    previous = logger.propagate
    logger.propagate = True
    try:
        yield
    finally:
        logger.propagate = previous


@pytest.fixture
def temp_workspace() -> Generator[Path, None, None]:
    """Create a temporary workspace directory for testing."""
    with tempfile.TemporaryDirectory() as tmpdir:
        workspace = Path(tmpdir)
        # Create basic structure
        (workspace / "config").mkdir(parents=True, exist_ok=True)
        (workspace / "workspace").mkdir(parents=True, exist_ok=True)
        (workspace / "workspace" / "agent").mkdir(parents=True, exist_ok=True)
        (workspace / "workspace" / "agent" / "skills").mkdir(parents=True, exist_ok=True)
        (workspace / "logs").mkdir(parents=True, exist_ok=True)

        yield workspace


@pytest.fixture
def temp_config_file(temp_workspace: Path) -> Generator[Path, None, None]:
    """Create a temporary config.yaml file."""
    config_content = """
# Test configuration
model:
  provider: "test_provider"
  name: "test_model"
  api_base: "https://test.api.com"
  api_key: "${TEST_API_KEY:-default_key}"

channels:
  web:
    enabled: true

react:
  evolution:
    skill_evolution: true
    auto_save: false

heartbeat:
  every: "30 * * * *"
  target: "web"
"""
    config_file = temp_workspace / "config" / "config.yaml"
    config_file.write_text(config_content, encoding="utf-8")
    yield config_file


@pytest.fixture
def mock_env_vars(monkeypatch: pytest.MonkeyPatch) -> None:
    """Set up mock environment variables."""
    monkeypatch.setenv("MODEL_PROVIDER", "test_provider")
    monkeypatch.setenv("MODEL_NAME", "test_model")
    monkeypatch.setenv("API_BASE", "https://test.api.com")
    monkeypatch.setenv("API_KEY", "test_api_key")
    monkeypatch.setenv("LOG_LEVEL", "DEBUG")


@pytest.fixture
def sample_skill_md(temp_workspace: Path) -> Path:
    """Create a sample SKILL.md file."""
    skills_dir = temp_workspace / "workspace" / "agent" / "skills"
    skill_dir = skills_dir / "test-skill"
    skill_dir.mkdir(parents=True, exist_ok=True)

    skill_md = skill_dir / "SKILL.md"
    skill_md.write_text("""---
name: test-skill
description: A test skill for unit testing
version: 1.0.0
author: Test Author
tags: [test]
---

# Test Skill

This is a test skill for unit testing purposes.

## Instructions

- Use this skill for testing
- Follow the examples below

## Examples

### Example 1: Basic usage

Input: "test"
Output: "test result"

## Troubleshooting

### Common issues

- Issue: Test fails
  Solution: Check configuration
""", encoding="utf-8")

    return skill_md


@pytest.fixture
def sample_messages():
    """Sample message list for testing signal detection."""
    return [
        {
            "role": "user",
            "content": "Help me with a task",
        },
        {
            "role": "assistant",
            "content": "I'll help you with that task",
            "tool_calls": [
                {
                    "name": "file.read",
                    "arguments": '{"file_path": "/path/to/test-skill/SKILL.md"}',
                }
            ],
        },
        {
            "role": "tool",
            "content": "Error: File not found",
            "name": "file.read",
        },
        {
            "role": "user",
            "content": "不对，应该这样做",
        },
    ]
