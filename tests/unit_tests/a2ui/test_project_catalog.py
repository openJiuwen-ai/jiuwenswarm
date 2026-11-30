# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Regression coverage for the merged "Basic + Chart" project catalog."""

from __future__ import annotations

import pytest


def test_project_catalog_merges_chart_into_basic_components():
    from jiuwenswarm.server.runtime.a2ui.project_catalog import (
        PROJECT_CATALOG_ID,
        PROJECT_CATALOG_NAME,
    )
    from jiuwenswarm.server.runtime.a2ui.protocol import get_protocol_spec

    spec = get_protocol_spec()
    catalog = spec.catalog

    assert catalog.name == PROJECT_CATALOG_NAME
    assert catalog.catalog_id == PROJECT_CATALOG_ID
    components = catalog.catalog_schema["components"]
    assert "Text" in components
    assert "Button" in components
    assert "Chart" in components


def test_project_catalog_registers_exactly_one_catalog():
    from jiuwenswarm.server.runtime.a2ui.project_catalog import PROJECT_CATALOG_ID
    from jiuwenswarm.server.runtime.a2ui.protocol import get_protocol_spec

    spec = get_protocol_spec()

    assert spec.schema_manager.supported_catalog_ids == [PROJECT_CATALOG_ID]


def test_project_catalog_provider_does_not_mutate_basic_catalog():
    from a2ui.basic_catalog.provider import BasicCatalog

    from jiuwenswarm.server.runtime.a2ui.project_catalog import ProjectCatalogProvider

    provider = ProjectCatalogProvider("0.8")
    first = provider.load()
    first["components"]["Text"]["mutated"] = True

    second = provider.load()
    assert "mutated" not in second["components"]["Text"]

    basic = BasicCatalog.get_config(version="0.8").provider.load()
    assert "mutated" not in basic["components"]["Text"]
    assert "Chart" not in basic["components"]


def test_project_catalog_rejects_unsupported_version():
    from jiuwenswarm.server.runtime.a2ui.project_catalog import (
        get_project_catalog_config,
    )

    with pytest.raises(ValueError, match="Unsupported A2UI protocol version"):
        get_project_catalog_config("0.9")


def test_project_examples_load_and_validate():
    from jiuwenswarm.server.runtime.a2ui.protocol import get_protocol_spec

    spec = get_protocol_spec()
    names = {example.name for example in spec.load_examples()}

    assert "chart_literal_multi_series" in names
    assert "chart_data_binding" in names

    rendered = spec.render_examples(validate=True)
    assert "---BEGIN chart_literal_multi_series---" in rendered
    assert "---BEGIN chart_data_binding---" in rendered


def test_prompt_and_repair_share_the_same_chart_catalog():
    from jiuwenswarm.server.runtime.a2ui.protocol import get_protocol_spec

    spec = get_protocol_spec()
    prompt = spec.build_prompt("en")

    assert '"Chart"' in prompt
    assert '"line"' in prompt
    assert '"bar"' in prompt
    assert '"column"' in prompt
    assert '"categories"' in prompt
    assert '"series"' in prompt
    assert "line/bar/column" in prompt

    repair_prompt = spec.build_repair_prompt("invalid content", "boom")
    assert '"Chart"' in repair_prompt
    assert '"categories"' in repair_prompt


def test_zh_prompt_contains_chart_selection_rule():
    from jiuwenswarm.server.runtime.a2ui.protocol import get_protocol_spec

    prompt = get_protocol_spec().build_prompt("zh")

    assert "Chart" in prompt
    assert "line/bar/column" in prompt
    assert "字面量数据或 data model path" in prompt


def test_chart_contract_details_live_in_schema_not_prompt_prose():
    """The prompt keeps only a short selection rule; limits stay in the schema."""
    from jiuwenswarm.server.runtime.a2ui.prompt_instructions import (
        build_a2ui_autonomy_instruction,
    )

    instruction = build_a2ui_autonomy_instruction("en")

    assert "Chart component" in instruction
    assert "10000" not in instruction
    assert "2000" not in instruction

    from jiuwenswarm.server.runtime.a2ui.protocol import get_protocol_spec

    prompt = get_protocol_spec().build_prompt("en")
    assert '"maxItems": 8' in prompt
    assert '"maximum": 640' in prompt
