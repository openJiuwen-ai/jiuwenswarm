from types import SimpleNamespace

import pytest

from openjiuwen.core.foundation.tool import ToolCard, ToolExposure

from jiuwenswarm.agents.harness.common.rails.tool_retrieval_prompt_rail import ToolRetrievalPromptRail
from jiuwenswarm.agents.harness.ptc.declarations import PTC_OUTER_DIRECT_TOOLS, PTCTypeDeclarationGenerator
from jiuwenswarm.agents.harness.common.tools.tool_retrieval_toolkits import ToolRetrievalToolkit
from jiuwenswarm.agents.harness.ptc.rail import PTCRail
from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter


@pytest.mark.parametrize(
    "name", sorted(PTC_OUTER_DIRECT_TOOLS)
)
def test_registered_ptc_tool_is_outer_only(name):
    card = SimpleNamespace(name=name, exposure=ToolExposure.DIRECT)
    partition = PTCTypeDeclarationGenerator.partition_tools([card])
    assert partition.outer_direct_names == (name,)
    assert name not in partition.all_script_tool_names
    assert not partition.deferred_cards


@pytest.mark.parametrize("initialized", [False, True])
def test_ptc_discovery_excludes_all_outer_tools_even_before_exposure_normalization(initialized):
    cards = [
        ToolCard(id=name, name=name, description=name, input_params={}, exposure=ToolExposure.DEFERRED)
        for name in sorted(PTC_OUTER_DIRECT_TOOLS | {"ordinary_deferred_tool"})
    ]
    adapter = object.__new__(JiuWenSwarmDeepAdapter)
    adapter._session_instance_mode = "ptc"
    adapter._tool_cards = cards
    manager = SimpleNamespace(list=lambda: cards, list_tool_cards=lambda: cards)
    adapter._instance = SimpleNamespace(ability_manager=manager) if initialized else None
    toolkit = ToolRetrievalToolkit(
        deferred_tools_provider=adapter._collect_deferred_tool_infos, session_scope="fixture"
    )
    assert set(toolkit.deferred_tool_infos()) == {"ordinary_deferred_tool"}
    assert all(card.exposure == ToolExposure.DEFERRED for card in cards)
    PTCRail._expose_outer_tools(SimpleNamespace(ability_manager=manager))
    assert set(toolkit.deferred_tool_infos()) == {"ordinary_deferred_tool"}
    assert all(card.exposure == ToolExposure.DIRECT for card in cards if card.name in PTC_OUTER_DIRECT_TOOLS)
    adapter._session_instance_mode = "agent"
    for card in cards:
        card.exposure = ToolExposure.DEFERRED
    assert set(toolkit.deferred_tool_infos()) == set(PTC_OUTER_DIRECT_TOOLS) | {"ordinary_deferred_tool"}


@pytest.mark.parametrize("language", ["cn", "en"])
def test_multimodal_tools_moved_to_direct_are_not_reported_unavailable(language):
    names = sorted(PTC_OUTER_DIRECT_TOOLS)
    cards = [SimpleNamespace(name=name, exposure=ToolExposure.DIRECT) for name in names]
    agent = SimpleNamespace(ability_manager=SimpleNamespace(list=lambda: cards))
    content = ToolRetrievalPromptRail._render_catalog_delta(
        {}, {}, names + ["disabled_tool"], agent=agent, language=language, version=2
    )
    for name in names:
        assert content.count(f"**{name}**") == 1
    assert "disabled_tool" in content
    assert ("Moved to top-level direct tools" if language == "en" else "已移至外层直调") in content
    assert ("Removed (unavailable now)" if language == "en" else "删除（当前不可用）") in content


def test_deferred_tool_is_not_misclassified_as_direct():
    cards = [SimpleNamespace(name="video_understanding", exposure=ToolExposure.DEFERRED)]
    agent = SimpleNamespace(ability_manager=SimpleNamespace(list=lambda: cards))
    content = ToolRetrievalPromptRail._render_catalog_delta(
        {}, {}, ["video_understanding"], agent=agent, language="en", version=2
    )
    assert "Removed (unavailable now)" in content
    assert "Moved to top-level direct tools" not in content
