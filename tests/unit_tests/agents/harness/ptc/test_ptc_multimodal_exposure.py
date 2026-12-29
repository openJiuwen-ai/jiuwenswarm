# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Outer-only tools remain visible with progressive discovery enabled."""

from types import SimpleNamespace

import pytest
from openjiuwen.core.single_agent.ability_manager import AbilityManager
from openjiuwen.core.foundation.tool import ToolCard, ToolExposure
from openjiuwen.harness.rails.progressive_tool_rail import ProgressiveToolRail

from jiuwenswarm.agents.harness.ptc.bridge import PTCSubCallBridge
from jiuwenswarm.agents.harness.ptc.declarations import (
    PTC_ENTRY_TOOLS,
    PTC_OUTER_DIRECT_TOOLS,
    PTCTypeDeclarationGenerator,
)
from jiuwenswarm.agents.harness.ptc.rail import PTCRail
from jiuwenswarm.agents.harness.ptc.runtime.base import PTCSubCallError


@pytest.mark.asyncio
async def test_outer_tools_remain_direct_with_progressive_discovery():
    cards = [ToolCard(id=name, name=name, description=name, exposure=ToolExposure.DEFERRED)
             for name in sorted(PTC_OUTER_DIRECT_TOOLS)]
    deferred = ToolCard(id="memory_search", name="memory_search", description="Search memory",
                        exposure=ToolExposure.DEFERRED)
    cards.append(deferred)
    manager = SimpleNamespace(list=lambda: cards, list_tool_cards=lambda: cards)
    agent = SimpleNamespace(ability_manager=manager)
    entry_tools = [card.tool_info() for card in cards if card.name in PTC_ENTRY_TOOLS]
    ctx = SimpleNamespace(agent=agent, session=None, inputs=SimpleNamespace(tools=entry_tools))
    rail = PTCRail()
    await rail.before_invoke(ctx)
    await rail.before_model_call(ctx)

    assert PTC_OUTER_DIRECT_TOOLS <= {tool.name for tool in ctx.inputs.tools}
    progressive = ProgressiveToolRail(config=None)
    documents = progressive._list_registered_deferred_tool_documents(agent)
    assert {doc.tool_info.name for doc in documents} == {"memory_search"}
    partition = rail.frozen_partition
    assert not PTC_OUTER_DIRECT_TOOLS.intersection(partition.all_script_tool_names)

    async def execute(name, args):
        pytest.fail("Outer tools must not be dispatched from scripts")

    bridge = PTCSubCallBridge(run_id="test", description="test", parent_tool_call_id="test",
                              allowed_tool_names=partition.all_script_tool_names, executor=execute)
    for name in PTC_OUTER_DIRECT_TOOLS:
        with pytest.raises(PTCSubCallError, match="not callable inside PTC scripts"):
            await bridge.invoke_tool("tool_call", {"name": name, "args": {}})


@pytest.mark.asyncio
async def test_multimodal_switch_on_after_ptc_prompt_is_frozen():
    cards = [ToolCard(id="run_code", name="run_code", description="run code")]
    manager = SimpleNamespace(list=lambda: cards, list_tool_cards=lambda: cards)
    agent = SimpleNamespace(ability_manager=manager)
    ctx = SimpleNamespace(agent=agent, session=None, inputs=SimpleNamespace(tools=[]))
    rail = PTCRail()
    await rail.before_invoke(ctx)
    await rail.before_model_call(ctx)

    card = ToolCard(id="image_ocr", name="image_ocr", description="OCR", exposure=ToolExposure.DEFERRED)
    cards.append(card)
    ctx.inputs.tools = []
    await rail.before_model_call(ctx)
    assert card.exposure == ToolExposure.DIRECT
    assert "image_ocr" in {tool.name for tool in ctx.inputs.tools}
    assert "image_ocr" not in rail.frozen_partition.all_script_tool_names
    assert not ProgressiveToolRail(config=None)._list_registered_deferred_tool_documents(agent)

    cards.remove(card)
    ctx.inputs.tools = []
    await rail.before_model_call(ctx)
    assert "image_ocr" not in {tool.name for tool in ctx.inputs.tools}


def test_coding_memory_tools_are_outer_only_when_registered():
    names = {
        "agent_memory_coding_memory_write",
        "agent_memory_coding_memory_read",
        "agent_memory_coding_memory_edit",
    }
    search = "agent_memory_coding_memory_search"
    cards = [ToolCard(id=name, name=name, description=name, exposure=ToolExposure.DEFERRED)
             for name in sorted(names | {search})]
    partition = PTCTypeDeclarationGenerator.partition_tools(cards)
    assert set(partition.outer_direct_names) == names
    assert set(partition.all_script_tool_names) == {search}
    assert {item["name"] for item in partition.all_tools_metadata} == {search}

    # The allowlist must not create tools when the memory provider is absent.
    assert not PTCTypeDeclarationGenerator.partition_tools([]).outer_direct_names


@pytest.mark.asyncio
async def test_stateless_outer_tools_stay_direct_after_manager_reads():
    manager = AbilityManager()
    manager.set_tool_exposure_policy(True)
    names = {"generate_video", "check_video_status", "generate_visual", "video_understanding"}
    for name in sorted(names | {"memory_search"}):
        manager.add(ToolCard(id=name, name=name, description=name, stateless=True))
    agent = SimpleNamespace(ability_manager=manager)
    ctx = SimpleNamespace(agent=agent, session=None, inputs=SimpleNamespace(tools=[]))
    rail = PTCRail()
    await rail.before_invoke(ctx)
    await rail.before_model_call(ctx)

    assert names <= {tool.name for tool in ctx.inputs.tools}
    assert all(manager.get(name).exposure == ToolExposure.DIRECT for name in names)
    documents = ProgressiveToolRail(config=None)._list_registered_deferred_tool_documents(agent)
    assert {doc.tool_info.name for doc in documents} == {"memory_search"}
    assert not names.intersection(rail.frozen_partition.all_script_tool_names)

    other_manager = AbilityManager()
    other_manager.set_tool_exposure_policy(True)
    other_manager.add(manager.get("generate_video"))
    assert other_manager.get("generate_video").exposure == ToolExposure.DEFERRED
    assert manager.get("generate_video").exposure == ToolExposure.DIRECT

    manager.add(ToolCard(id="generate_image", name="generate_image", description="image", stateless=True))
    ctx.inputs.tools = []
    await rail.before_model_call(ctx)
    assert manager.get("generate_image").exposure == ToolExposure.DIRECT
    assert "generate_image" in {tool.name for tool in ctx.inputs.tools}
