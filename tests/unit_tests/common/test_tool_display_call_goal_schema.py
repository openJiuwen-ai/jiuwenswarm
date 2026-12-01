# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""``inject_call_goal_schema`` must keep the injected ``call_goal`` compatible
with the host schema.

Regression (OfficeAce 1.10.0 fact-check): ``web_flash`` declared
``maxProperties: 1`` to express "exactly one action". Injecting an optional
``call_goal`` without widening that limit left the model with a contradiction:
obey "always fill call_goal" and "at most one top-level key" at the same time.
kimi-k3 resolved it by emitting only ``{"call_goal": ...}``, which the harness
strips before invocation, so the tool received ``{}`` and failed.
"""

# pylint: disable=protected-access

import copy

from jiuwenswarm.common.tool_display import inject_call_goal_schema


def test_max_properties_is_widened_by_one_for_the_injected_call_goal() -> None:
    parameters = {
        "type": "object",
        "properties": {"search": {"type": "object"}, "fetch": {"type": "object"}},
        "minProperties": 1,
        "maxProperties": 1,
        "additionalProperties": False,
    }

    inject_call_goal_schema(parameters)

    assert parameters["maxProperties"] == 2
    assert parameters["minProperties"] == 1
    assert "call_goal" in parameters["properties"]
    assert set(parameters["properties"]) == {"search", "fetch", "call_goal"}


def test_schema_without_max_properties_only_gains_call_goal() -> None:
    parameters = {
        "type": "object",
        "properties": {"query": {"type": "string"}},
        "required": ["query"],
    }
    before = copy.deepcopy(parameters)

    inject_call_goal_schema(parameters)

    assert "maxProperties" not in parameters
    assert parameters["required"] == before["required"]
    assert set(parameters["properties"]) == {"query", "call_goal"}


def test_existing_call_goal_definition_is_not_overwritten() -> None:
    own_goal = {"type": "string", "maxLength": 10, "description": "own"}
    parameters = {
        "type": "object",
        "properties": {"query": {"type": "string"}, "call_goal": own_goal},
        "maxProperties": 2,
    }

    inject_call_goal_schema(parameters)

    assert parameters["properties"]["call_goal"] == own_goal
    # The host already accounted for its own call_goal; do not widen again.
    assert parameters["maxProperties"] == 2


def test_nested_max_properties_is_left_alone() -> None:
    inner = {
        "type": "object",
        "properties": {"query": {"type": "string"}},
        "maxProperties": 1,
    }
    parameters = {"type": "object", "properties": {"search": inner}}

    inject_call_goal_schema(parameters)

    assert parameters["properties"]["search"] == {
        "type": "object",
        "properties": {"query": {"type": "string"}},
        "maxProperties": 1,
    }


def test_non_integer_max_properties_is_not_touched() -> None:
    parameters = {
        "type": "object",
        "properties": {"query": {"type": "string"}},
        "maxProperties": "1",
    }

    inject_call_goal_schema(parameters)

    assert parameters["maxProperties"] == "1"
