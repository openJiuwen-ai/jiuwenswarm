from copy import deepcopy

import pytest

from jiuwenswarm.server.runtime.agent_adapter.relay_thinking import adapt_model, relay_fields
from jiuwenswarm.server.runtime.agent_adapter.model_factory import build_model_from_entry


@pytest.mark.parametrize("name", ["glm-5.3", "kimi-k3-test-1009"])
@pytest.mark.parametrize(("depth", "effort"), [
    ("default", "low"), ("off", "low"), ("on", "high"), ("low", "low"),
    ("medium", "high"), ("high", "max"),
])
def test_product_depth(name, depth, effort):
    values = relay_fields(name, "openai", "", {}, depth=depth)
    assert values["reasoning_effort"] == effort
    assert ("extra_body" in values) == name.startswith("glm")


@pytest.mark.parametrize("name", ["glm-5", "glm-5.1", "glm-5.2", "deepseek-v4-pro"])
def test_toggle(name):
    assert relay_fields(name, "openai", "", {}) is None
    for depth in ("low", "medium", "high", "on", "off"):
        values = relay_fields(name, "openai", "", {}, depth=depth)
        assert values["extra_body"]["thinking"]["type"] == ("disabled" if depth == "off" else "enabled")
        assert values.get("reasoning_effort") == (depth if depth in {"low", "high"} else None)


@pytest.mark.parametrize("endpoint", ["https://api.deepseek.com/v1", "https://dashscope.aliyuncs.com/compatible-mode/v1"])
@pytest.mark.parametrize("level", ["low", "medium", "high", "off"])
def test_endpoint_protocol(endpoint, level):
    config = {"reasoning_level": level}
    values = relay_fields("deepseek-v4.1-flash-1017", "OpenAI", endpoint, config)
    on = level != "off"
    assert values.get("reasoning_effort") == ("high" if on else None)
    if "dashscope" in endpoint:
        assert values["extra_body"] == {"enable_thinking": on}
    else:
        assert values["extra_body"] == {"thinking": {"type": "enabled" if on else "disabled"}}


@pytest.mark.parametrize("endpoint", ["https://api.deepseek.com.example", "https://dashscope.aliyuncs.com/compatible-mode2"])
def test_do_not_remap_unknown_endpoints_or_models(endpoint):
    assert relay_fields("deepseek-v4-pro", "openai", endpoint, {"reasoning_level": "medium"}) is None
    for name in ("qwen", "glm-5.31", "kimi-k30"):
        assert relay_fields(name, "openai", endpoint, {}) is None


def test_no_pollution_or_second_encoder():
    client = {"model_name": "glm-5.3", "api_base": "http://127.0.0.1:1/v1",
              "client_provider": "OpenAI", "api_key": "test"}
    raw = {"temperature": 0.1, "extra_body": {"custom": 1, "thinking": {"type": "enabled"}},
           "reasoning_effort": "high"}
    model = build_model_from_entry(client, raw)
    before = deepcopy(model.model_config.model_dump())
    updated = adapt_model(model, raw)
    assert updated.model_config.reasoning_effort == "high"
    assert updated.model_config.reasoning is None
    assert updated.model_config.extra_body == raw["extra_body"]
    assert updated.model_config.temperature == 0.1
    assert model.model_config.model_dump() == before


def test_clear_stale_controls_on_target():
    client = {"model_name": "kimi-k3", "api_base": "http://127.0.0.1:1/v1",
              "client_provider": "OpenAI", "api_key": "test"}
    raw = {"extra_body": {"thinking": {"type": "enabled"}}, "reasoning_effort": "high"}
    model = build_model_from_entry(client, raw)
    updated = adapt_model(model, {})
    assert not updated.model_config.extra_body
    assert updated.model_config.reasoning_effort == "low"
    assert model.model_config.extra_body == raw["extra_body"]
