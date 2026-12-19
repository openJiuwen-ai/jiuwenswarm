# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""A group that depends on an unknown connector is not kept (#8164)."""

from __future__ import annotations

from pathlib import Path

import pytest

from jiuwenswarm.server.runtime import extension_package_manager as packages


@pytest.fixture
def isolated(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Replace the copy, the probe and the rollback; return what got rolled back."""
    discarded: list[str] = []
    monkeypatch.setattr(packages, "import_agent_group_definition", lambda params: {"id": "demo.group"})
    monkeypatch.setattr(
        packages, "_resolve_agent_group_definition_dir",
        lambda package_id: (Path("/tmp/demo.group"), "local"),
    )
    monkeypatch.setattr(packages, "agent_group_connector_names", lambda root: ["ghost-mcp"])
    monkeypatch.setattr(packages, "_discard_imported_agent_group", discarded.append)
    return discarded


@pytest.mark.asyncio
async def test_unknown_member_connector_drops_the_import(
    isolated: list[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _probe(names: list[str]) -> list[str]:
        return ["ghost-mcp"]

    monkeypatch.setattr(packages, "_unknown_plugin_connectors", _probe)

    with pytest.raises(ValueError) as error:
        await packages.import_agent_group_definition_checked({"path": "/tmp/demo.zip"})

    assert "mcp 'ghost-mcp' not found" in str(error.value)
    assert isolated == ["demo.group"]


@pytest.mark.asyncio
async def test_resolvable_connectors_keep_the_import(
    isolated: list[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _probe(names: list[str]) -> list[str]:
        return []

    monkeypatch.setattr(packages, "_unknown_plugin_connectors", _probe)

    result = await packages.import_agent_group_definition_checked({"path": "/tmp/demo.zip"})

    assert result == {"id": "demo.group"}
    assert isolated == []


@pytest.mark.asyncio
async def test_a_failing_probe_keeps_the_import(
    isolated: list[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A flaky catalogue must not delete a valid package."""

    async def _probe(names: list[str]) -> list[str]:
        raise RuntimeError("hub unreachable")

    monkeypatch.setattr(packages, "_unknown_plugin_connectors", _probe)

    result = await packages.import_agent_group_definition_checked({"path": "/tmp/demo.zip"})

    assert result == {"id": "demo.group"}
    assert isolated == []