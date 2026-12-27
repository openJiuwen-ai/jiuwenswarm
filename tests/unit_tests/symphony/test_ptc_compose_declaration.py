from jiuwenswarm.agents.harness.common.tools.symphony_toolkits import SymphonyToolkit
from jiuwenswarm.agents.harness.ptc.declarations import PTCTypeDeclarationGenerator


def test_compose_is_script_direct_when_enabled():
    cards = [tool.card for tool in SymphonyToolkit().get_tools(
        {"symphony": {"orchestration": {"enabled": True}}}
    )]
    partition = PTCTypeDeclarationGenerator.partition_tools(cards)

    assert [card.name for card in partition.high_freq_direct_cards] == ["symphony_compose_graph"]
    assert {card.name for card in partition.deferred_cards} == {
        "symphony_read_graph", "symphony_refresh_graph",
    }
    declarations = PTCTypeDeclarationGenerator.render_ts_declarations(partition.high_freq_direct_cards)
    assert "symphony_compose_graph(args: {" in declarations
    assert "query: string;" in declarations
    assert 'mode?: "fast" | "beam";' in declarations


def test_compose_is_absent_when_symphony_is_disabled():
    cards = [tool.card for tool in SymphonyToolkit().get_tools(
        {"symphony": {"orchestration": {"enabled": False}}}
    )]
    partition = PTCTypeDeclarationGenerator.partition_tools(cards)
    assert not partition.high_freq_direct_cards
    assert "symphony_compose_graph" not in partition.all_script_tool_names
