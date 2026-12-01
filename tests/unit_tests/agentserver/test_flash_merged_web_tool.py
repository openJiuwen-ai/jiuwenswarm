from __future__ import annotations

import pytest
from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError

from jiuwenswarm.agents.harness.flash.tools import web_flash


class _ChildTool:
    def __init__(self, label: str, calls: list[tuple[str, dict]]) -> None:
        self._label = label
        self._calls = calls

    async def invoke(self, inputs: dict):
        self._calls.append((self._label, inputs))
        return {"tool": self._label, "inputs": inputs}


def test_web_flash_schema_validates_nested_actions() -> None:
    """Nested action objects keep their own validation rules.

    "Exactly one action" is no longer expressed through top-level
    ``maxProperties`` (it conflicts with the injected ``call_goal`` and with
    flattened shortcuts); the runtime dispatcher enforces it instead, see
    ``test_web_flash_runtime_rejects_multiple_actions``.
    """
    schema = web_flash._input_params("cn")
    validate = Draft202012Validator(schema).validate

    validate({"search": {"query": "current news"}})
    validate({"search": {"query": "current news", "search_source": "bocha"}})
    validate({"fetch": {"url": ["https://example.com"]}})
    validate({"images": {"query": "签约现场"}})
    validate({"images": {"query": "签约现场", "max_images": 2, "search_mode": "paid"}})

    invalid = [
        {},
        {"search": {}},
        {"fetch": {"url": []}},
        {"fetch": {"url": "https://example.com"}},
        {"search": {"query": "q", "provider": "paid"}},
        {"search": {"query": "q", "search_source": "not-a-provider"}},
        {"images": {}},
        {"images": {"query": ""}},
        {"images": {"query": "q", "max_images": 99}},
        {"images": {"query": "q", "unknown": 1}},
    ]
    for inputs in invalid:
        with pytest.raises(ValidationError):
            validate(inputs)


def test_web_flash_top_level_schema_has_no_max_properties() -> None:
    """``maxProperties`` at the top level is incompatible with the injected
    ``call_goal`` (a ``{call_goal, search}`` call would violate it) and with
    flattened shortcuts, so it must not be present."""
    schema = web_flash._input_params("cn")

    assert "maxProperties" not in schema
    assert schema["additionalProperties"] is False


def test_web_flash_schema_accepts_flattened_search_and_fetch_args() -> None:
    """Regression: models flatten ``search``/``fetch`` fields to the top level
    (``{"query": ..., "max_results": 8}``), which ``additionalProperties: false``
    used to reject with ``extra_forbidden`` before reaching the tool."""
    schema = web_flash._input_params("cn")
    validate = Draft202012Validator(schema).validate

    validate({"query": "current news", "max_results": 8})
    validate({"query": "current news", "search_source": "bocha", "max_results": 10})
    validate({"url": ["https://example.com"]})
    validate({"url": "https://example.com", "max_chars": 6000})

    invalid = [
        {"query": ""},
        {"query": "q", "max_results": 0},
        {"query": "q", "search_source": "not-a-provider"},
        {"query": "q", "provider": "paid"},
        {"url": []},
        {"url": "https://example.com", "max_chars": -1},
    ]
    for inputs in invalid:
        with pytest.raises(ValidationError):
            validate(inputs)


@pytest.mark.asyncio
async def test_web_flash_dispatches_to_mainline_backends(monkeypatch) -> None:
    calls: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        web_flash,
        "JiuwenHarnessWebSearchTool",
        lambda **_kwargs: _ChildTool("search", calls),
    )
    monkeypatch.setattr(
        web_flash,
        "JiuwenHarnessFetchWebpageTool",
        lambda **_kwargs: _ChildTool("fetch", calls),
    )
    tool = web_flash.build_web_flash_tool(agent_id="agent", language="cn")

    assert await tool.invoke({"search": {"query": "q"}}) == {
        "tool": "search",
        "inputs": {"query": "q"},
    }
    assert await tool.invoke({"fetch": {"url": ["https://example.com"]}}) == {
        "tool": "fetch",
        "inputs": {"url": ["https://example.com"]},
    }
    assert [name for name, _inputs in calls] == ["search", "fetch"]


@pytest.mark.asyncio
async def test_web_flash_flattened_search_args_are_normalized_to_search_backend(
    monkeypatch,
) -> None:
    calls: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        web_flash,
        "JiuwenHarnessWebSearchTool",
        lambda **_kwargs: _ChildTool("search", calls),
    )
    monkeypatch.setattr(
        web_flash,
        "JiuwenHarnessFetchWebpageTool",
        lambda **_kwargs: _ChildTool("fetch", calls),
    )
    tool = web_flash.build_web_flash_tool(agent_id="agent", language="cn")

    # Full path through LocalFunction.invoke: SchemaUtils fills defaults for every
    # top-level property (``url=None``, ``max_chars=20000`` ...), so the dispatcher
    # must key on the presence of ``query``, not on "any flattened key present".
    await tool.invoke({"query": "current news", "max_results": 5, "search_source": "bocha"})

    assert calls == [
        (
            "search",
            {"query": "current news", "max_results": 5, "search_source": "bocha"},
        )
    ]


@pytest.mark.asyncio
async def test_web_flash_flattened_url_is_normalized_to_fetch_backend(monkeypatch) -> None:
    calls: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        web_flash,
        "JiuwenHarnessWebSearchTool",
        lambda **_kwargs: _ChildTool("search", calls),
    )
    monkeypatch.setattr(
        web_flash,
        "JiuwenHarnessFetchWebpageTool",
        lambda **_kwargs: _ChildTool("fetch", calls),
    )
    tool = web_flash.build_web_flash_tool(agent_id="agent", language="cn")

    await tool.invoke({"url": "https://example.com", "max_chars": 6000})

    assert calls == [("fetch", {"url": ["https://example.com"], "max_chars": 6000})]


@pytest.mark.asyncio
async def test_web_flash_nested_action_wins_over_flattened_shortcuts(monkeypatch) -> None:
    """A nested action object takes precedence; unrelated flattened defaults
    (auto-filled by SchemaUtils) must not turn one action into two."""
    calls: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        web_flash,
        "JiuwenHarnessWebSearchTool",
        lambda **_kwargs: _ChildTool("search", calls),
    )
    monkeypatch.setattr(
        web_flash,
        "JiuwenHarnessFetchWebpageTool",
        lambda **_kwargs: _ChildTool("fetch", calls),
    )
    tool = web_flash.build_web_flash_tool(agent_id="agent", language="cn")

    await tool.invoke({"search": {"query": "q"}})

    assert calls == [("search", {"query": "q"})]


@pytest.mark.asyncio
async def test_web_flash_passes_explicit_search_source_to_mainline_backend(
    monkeypatch,
) -> None:
    calls: list[dict] = []

    class _SearchBackend:
        async def invoke(self, inputs: dict):
            calls.append(inputs)
            return {"ok": True}

    monkeypatch.setattr(
        web_flash,
        "JiuwenHarnessWebSearchTool",
        lambda **_kwargs: _SearchBackend(),
    )
    monkeypatch.setattr(
        web_flash,
        "JiuwenHarnessFetchWebpageTool",
        lambda **_kwargs: _ChildTool("fetch", []),
    )
    tool = web_flash.build_web_flash_tool(agent_id="agent")

    await tool.invoke(
        {
            "search": {
                "query": "华为技术有限公司 工商登记信息",
                "search_source": "bocha",
            }
        }
    )

    assert calls == [
        {
            "query": "华为技术有限公司 工商登记信息",
            "search_source": "bocha",
        }
    ]


@pytest.mark.asyncio
async def test_web_flash_explicit_search_source_reaches_web_search_impl(
    monkeypatch,
) -> None:
    calls: list[dict] = []

    async def fake_run(
        query,
        *,
        search_mode="default",
        search_source=None,
        max_results=None,
        cache=None,
    ):
        calls.append(
            {
                "query": query,
                "search_mode": search_mode,
                "search_source": search_source,
                "max_results": max_results,
            }
        )
        return "ok"

    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.tools.web_search.tool.run_web_search",
        fake_run,
    )
    tool = web_flash.build_web_flash_tool(agent_id="agent", language="cn")

    result = await tool.invoke(
        {
            "search": {
                "query": "华为技术有限公司 工商登记信息",
                "search_source": "bocha",
                "max_results": 10,
            }
        }
    )

    assert result == "ok"
    assert calls == [
        {
            "query": "华为技术有限公司 工商登记信息",
            "search_mode": "default",
            "search_source": "bocha",
            "max_results": 10,
        }
    ]


@pytest.mark.asyncio
async def test_web_flash_images_action_returns_image_paths(monkeypatch) -> None:
    captured: dict = {}

    class _Outcome:
        error = ""

        def to_content(self) -> str:
            return "downloaded 1 image"

        def as_dict(self) -> dict:
            return {"images": [{"local_path": "/tmp/a.png"}], "stats": {"downloaded": 1}}

    async def _fake_search_images(query: str, **kwargs):
        captured["query"] = query
        captured.update(kwargs)
        return _Outcome()

    monkeypatch.setattr(web_flash, "search_images", _fake_search_images)
    tool = web_flash.build_web_flash_tool(agent_id="agent", language="cn")

    result = await tool.invoke(
        {
            "images": {
                "query": "签约现场",
                "max_images": 2,
                "output_dir": "D:/slides/images",
            }
        }
    )

    assert result.data["content"] == "downloaded 1 image"
    assert result.data["images"] == [{"local_path": "/tmp/a.png"}]
    assert "multimodal" not in result.data
    assert captured["query"] == "签约现场"
    assert captured["max_images"] == 2
    assert captured["output_dir"] == "D:/slides/images"


@pytest.mark.asyncio
async def test_web_flash_images_action_reports_failure_when_outcome_has_error(
    monkeypatch,
) -> None:
    class _Outcome:
        error = "no search results"

        def to_content(self) -> str:
            return "Failed: no search results"

        def as_dict(self) -> dict:
            return {"images": [], "stats": {"records": 0}}

    async def _fake_search_images(query: str, **_kwargs):
        return _Outcome()

    monkeypatch.setattr(web_flash, "search_images", _fake_search_images)
    tool = web_flash.build_web_flash_tool(agent_id="agent", language="cn")

    result = await tool.invoke({"images": {"query": "签约现场"}})

    assert result.success is False
    assert result.error == "no search results"


@pytest.mark.asyncio
async def test_web_flash_runtime_rejects_multiple_actions(monkeypatch) -> None:
    calls: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        web_flash,
        "JiuwenHarnessWebSearchTool",
        lambda **_kwargs: _ChildTool("search", calls),
    )
    monkeypatch.setattr(
        web_flash,
        "JiuwenHarnessFetchWebpageTool",
        lambda **_kwargs: _ChildTool("fetch", calls),
    )
    tool = web_flash.build_web_flash_tool(agent_id="agent")

    with pytest.raises(Exception):
        await tool.invoke({"search": {"query": "q"}, "fetch": {"url": ["u"]}})
    assert calls == []


@pytest.mark.asyncio
async def test_web_flash_runtime_rejects_nested_and_flattened_different_actions(
    monkeypatch,
) -> None:
    calls: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        web_flash,
        "JiuwenHarnessWebSearchTool",
        lambda **_kwargs: _ChildTool("search", calls),
    )
    monkeypatch.setattr(
        web_flash,
        "JiuwenHarnessFetchWebpageTool",
        lambda **_kwargs: _ChildTool("fetch", calls),
    )
    tool = web_flash.build_web_flash_tool(agent_id="agent")

    with pytest.raises(Exception, match="exactly one web action object"):
        await tool.invoke({"fetch": {"url": ["u"]}, "query": "q"})
    assert calls == []


@pytest.mark.asyncio
async def test_web_flash_runtime_rejects_call_goal_only_arguments(monkeypatch) -> None:
    """Regression (OfficeAce 1.10.0 fact-check): the model emitted only
    ``call_goal``; after the harness strips it the tool receives ``{}``, which
    must fail loudly instead of silently picking an action."""
    calls: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        web_flash,
        "JiuwenHarnessWebSearchTool",
        lambda **_kwargs: _ChildTool("search", calls),
    )
    monkeypatch.setattr(
        web_flash,
        "JiuwenHarnessFetchWebpageTool",
        lambda **_kwargs: _ChildTool("fetch", calls),
    )
    tool = web_flash.build_web_flash_tool(agent_id="agent")

    with pytest.raises(Exception, match="exactly one web action object"):
        await tool.invoke({})
    assert calls == []
