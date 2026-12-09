from __future__ import annotations

import pytest
from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError
from openjiuwen.core.common.utils.schema_utils import SchemaUtils

from jiuwenswarm.agents.harness.flash.tools import web_flash
from jiuwenswarm.common.tool_display import inject_call_goal_schema


def _validate(arguments: dict) -> None:
    Draft202012Validator(web_flash._input_params("cn")).validate(arguments)


def _nested_action(schema: dict, name: str) -> dict:
    """The nested-object schema of an action (with or without a bare-value branch)."""
    action = schema["properties"][name]
    branches = action.get("anyOf")
    return branches[0] if branches else action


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


def test_web_flash_flattened_shortcuts_declare_no_schema_default() -> None:
    """Guardrail: SchemaUtils fills every top-level property before ``_invoke``
    (schema default when declared, ``None`` otherwise). With a default the
    dispatcher cannot tell an explicit ``max_results=8`` from "absent" and the
    explicit value is lost (the backend default is configuration-driven)."""
    schema = web_flash._input_params("cn")
    shortcuts = ("query", "max_results", "search_source", "url", "max_chars", "timeout_seconds", "use_cache")

    for key in shortcuts:
        assert "default" not in schema["properties"][key], key
    # The nested action fields keep their defaults (the backend schema for them).
    assert _nested_action(schema, "search")["properties"]["max_results"]["default"] == 8


def test_web_flash_explicit_flattened_values_survive_schema_filling() -> None:
    """Regression: an explicit flattened ``max_results=8`` used to be dropped
    because it equals the nested schema default, so the backend fell back to its
    configured default (e.g. 3) although the model asked for 8. Absent values are
    filled with ``None`` and must stay absent."""
    schema = web_flash._input_params("cn")

    filled = SchemaUtils.format_with_schema({"query": "q", "max_results": 8}, schema)
    assert web_flash.normalize_web_action(filled) == ("search", {"query": "q", "max_results": 8})

    filled = SchemaUtils.format_with_schema({"query": "q"}, schema)
    assert web_flash.normalize_web_action(filled) == ("search", {"query": "q"})

    filled = SchemaUtils.format_with_schema({"url": "https://example.com", "use_cache": False}, schema)
    assert web_flash.normalize_web_action(filled) == (
        "fetch",
        {"url": ["https://example.com"], "use_cache": False},
    )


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
    validate({"url": "https://example.com", "timeout_seconds": 30, "use_cache": False})

    invalid = [
        {"query": ""},
        {"query": "q", "max_results": 0},
        {"query": "q", "search_source": "not-a-provider"},
        {"query": "q", "provider": "paid"},
        {"url": []},
        {"url": "https://example.com", "max_chars": -1},
        {"url": "https://example.com", "timeout_seconds": 0},
        {"url": "https://example.com", "use_cache": "yes"},
        {"max_images": 3, "query": "cat"},
    ]
    for inputs in invalid:
        with pytest.raises(ValidationError):
            validate(inputs)


def test_web_flash_schema_with_injected_call_goal_accepts_goal_plus_action() -> None:
    """Regression (OfficeAce 1.10.0 fact-check, "finished without output"):
    ``inject_call_goal_schema`` is applied to every tool; with the former
    top-level ``maxProperties: 1`` the model could not emit ``call_goal`` next
    to the real action and sometimes emitted ``call_goal`` alone. The schema
    must accept the goal together with a nested *or* flattened action."""
    schema = web_flash._input_params("cn")
    inject_call_goal_schema(schema)
    validate = Draft202012Validator(schema).validate

    validate({"call_goal": "核实新闻来源", "search": {"query": "q"}})
    validate({"call_goal": "核实新闻来源", "query": "q", "max_results": 8})
    validate({"call_goal": "核实新闻来源", "url": "https://example.com"})


def test_web_flash_schema_keeps_images_nested_only() -> None:
    """Top-level ``query`` means search; images fields have no shortcuts."""
    schema = web_flash._input_params("cn")
    validate = Draft202012Validator(schema).validate

    validate({"images": {"query": "cat", "max_images": 3}})
    with pytest.raises(ValidationError):
        validate({"query": "cat", "max_images": 3})
    with pytest.raises(ValidationError):
        validate({"query": "cat", "output_dir": "workspace/img"})


# --- Bare-string actions -------------------------------------------------------
# Production (OfficeAce, openpangu-2.1-pro): {"search": "AI短剧 市场规模 2026"} and
# {"search": "AI短剧 监管 新规 2026", "max_results": 8}. The schema used to accept
# nested objects only, and the permission projection turned the resulting
# ``ValueError`` into ``[PERMISSION_DENIED] Invalid Flash action or resources``.
@pytest.mark.parametrize(
    "arguments",
    [
        {"search": "current news"},
        {"search": "current news", "max_results": 8},
        {"fetch": "https://example.com"},
        {"fetch": ["https://example.com/a", "https://example.com/b"]},
        {"images": "cat"},
    ],
)
def test_web_flash_schema_accepts_bare_string_actions(arguments: dict) -> None:
    _validate(arguments)
    # ``LocalFunction.invoke`` re-validates through a pydantic DynamicModel built
    # from the same schema; it must accept the string form as well.
    filled = SchemaUtils.format_with_schema(arguments, web_flash._input_params("cn"))
    assert filled["search"] == arguments.get("search")
    assert filled["fetch"] == arguments.get("fetch")
    assert filled["images"] == arguments.get("images")


@pytest.mark.parametrize(
    "arguments",
    [
        {"search": ""},
        {"search": "   "},
        {"search": 8},
        {"fetch": []},
        {"images": ["cat"]},
        # The nested object form stays strict.
        {"search": {"query": "q", "bogus": 1}},
    ],
)
def test_web_flash_schema_still_rejects_malformed_actions(arguments: dict) -> None:
    with pytest.raises(ValidationError):
        _validate(arguments)


def test_web_flash_nested_object_branch_stays_strict() -> None:
    """Accepting a bare value must not relax the nested object form."""
    schema = web_flash._input_params("cn")
    for name in ("search", "fetch", "images"):
        branches = schema["properties"][name]["anyOf"]
        assert len(branches) == 2, name
        nested = branches[0]
        assert nested["type"] == "object", name
        assert nested["additionalProperties"] is False, name
        assert nested["required"], name


@pytest.mark.parametrize(
    "arguments,expected",
    [
        ({"search": "current news"}, ("search", {"query": "current news"})),
        (
            {"search": "current news", "max_results": 8},
            ("search", {"query": "current news", "max_results": 8}),
        ),
        ({"fetch": "https://example.com"}, ("fetch", {"url": ["https://example.com"]})),
        (
            {"fetch": ["https://example.com/a", "https://example.com/b"]},
            ("fetch", {"url": ["https://example.com/a", "https://example.com/b"]}),
        ),
        ({"images": "cat"}, ("images", {"query": "cat"})),
        # An explicit nested object always wins over the bare string.
        (
            {"search": "ignored", "query": "flattened", "max_results": 5},
            ("search", {"query": "ignored", "max_results": 5}),
        ),
    ],
)
def test_web_flash_bare_string_actions_are_normalized(
    arguments: dict, expected: tuple[str, dict]
) -> None:
    assert web_flash.normalize_web_action(arguments) == expected
    filled = SchemaUtils.format_with_schema(arguments, web_flash._input_params("cn"))
    assert web_flash.normalize_web_action(filled) == expected


def test_web_flash_unrecognised_arguments_raise_invalid_argument() -> None:
    for arguments in ({"max_results": 8}, {"search": "q", "fetch": {"url": ["u"]}}, {}):
        with pytest.raises(web_flash.WebFlashArgumentError) as exc_info:
            web_flash.normalize_web_action(arguments)
        message = str(exc_info.value)
        assert message.startswith("[INVALID_ARGUMENT]")
        assert '{"search": {"query": "...", "max_results": 8}}' in message


@pytest.mark.parametrize(
    "arguments",
    [
        {"search": {"query": "q", "bogus": 1}},
        {"search": {"max_results": 8}},
        {"search": {"query": "q", "max_results": 99}},
        {"fetch": {"url": ["https://example.com"], "bogus": 1}},
        {"images": {"query": "q", "max_images": 99}},
        {"images": {"max_images": 2}},
    ],
)
def test_web_flash_malformed_nested_actions_raise_invalid_argument(
    arguments: dict,
) -> None:
    """The nested object keeps its published constraints at runtime.

    agent-core's schema check falls back to a pydantic model whose nested
    objects accept extra keys, so without this guard a malformed nested value
    would reach the web backends unchanged instead of telling the model.
    """
    with pytest.raises(web_flash.WebFlashArgumentError) as exc_info:
        web_flash.normalize_web_action(arguments)
    message = str(exc_info.value)
    assert message.startswith("[INVALID_ARGUMENT] web_flash: ")
    action = next(iter(arguments))
    assert message.split("web_flash: ", 1)[1].startswith(action), message


def test_web_flash_nested_fetch_url_string_is_normalized() -> None:
    """``{"fetch": {"url": "https://..."}}`` is the nested form of the bare value."""
    expected = ("fetch", {"url": ["https://example.com"]})
    arguments = {"fetch": {"url": "https://example.com"}}
    assert web_flash.normalize_web_action(arguments) == expected
    filled = SchemaUtils.format_with_schema(arguments, web_flash._input_params("cn"))
    assert web_flash.normalize_web_action(filled) == expected


@pytest.mark.asyncio
async def test_web_flash_malformed_nested_action_never_reaches_backend(monkeypatch) -> None:
    calls: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        web_flash,
        "JiuwenHarnessWebSearchTool",
        lambda **_kwargs: _ChildTool("search", calls),
    )
    tool = web_flash.build_web_flash_tool(agent_id="agent")

    with pytest.raises(web_flash.WebFlashArgumentError):
        await tool.invoke({"search": {"query": "q", "bogus": 1}})

    assert calls == []


@pytest.mark.asyncio
async def test_web_flash_bare_string_search_reaches_search_backend(monkeypatch) -> None:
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

    await tool.invoke({"search": "current news", "max_results": 3})
    await tool.invoke({"fetch": "https://example.com"})

    assert calls == [
        ("search", {"query": "current news", "max_results": 3}),
        ("fetch", {"url": ["https://example.com"]}),
    ]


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

    # Full path through LocalFunction.invoke: SchemaUtils fills every top-level
    # property the model did not write with ``None`` (``url=None`` ...), so the dispatcher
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
async def test_web_flash_flattened_fetch_options_are_normalized_to_fetch_backend(
    monkeypatch,
) -> None:
    calls: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        web_flash,
        "JiuwenHarnessFetchWebpageTool",
        lambda **_kwargs: _ChildTool("fetch", calls),
    )
    tool = web_flash.build_web_flash_tool(agent_id="agent", language="cn")

    await tool.invoke(
        {"url": "https://example.com", "timeout_seconds": 30, "use_cache": False}
    )

    (_action, inputs), = calls
    assert inputs["url"] == ["https://example.com"]
    assert inputs["timeout_seconds"] == 30
    assert inputs["use_cache"] is False


@pytest.mark.asyncio
async def test_web_flash_nested_action_wins_over_flattened_shortcuts(monkeypatch) -> None:
    """A nested action object without any top-level identifying field stays
    as-is; unrelated flattened ``None`` fills (auto-filled by SchemaUtils) must not
    turn one action into two."""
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
async def test_web_flash_nested_and_flattened_same_action_are_merged(monkeypatch) -> None:
    """``{"search": {"query": ...}, "max_results": 3}`` is one search whose
    max_results is 3 - the flattened value must not be dropped silently."""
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

    await tool.invoke({"search": {"query": "nested"}, "max_results": 3})
    await tool.invoke({"fetch": {"max_chars": 500}, "url": "https://example.com"})
    await tool.invoke(
        {"search": {"query": "nested", "max_results": 5}, "query": "flat", "max_results": 3}
    )
    # SchemaUtils fills the top-level shortcuts with ``None`` before ``_invoke``
    # when the model did not write them; nothing must leak into the nested object.
    await tool.invoke({"fetch": {"url": ["https://example.com"]}})
    # A non-default shortcut of another action carries no identifying field and
    # is ignored rather than creating a second (ambiguous) action.
    await tool.invoke({"search": {"query": "q"}, "use_cache": False})

    assert calls == [
        ("search", {"query": "nested", "max_results": 3}),
        ("fetch", {"max_chars": 500, "url": ["https://example.com"]}),
        # Explicit nested values win over flattened shortcuts.
        ("search", {"query": "nested", "max_results": 5}),
        ("fetch", {"url": ["https://example.com"]}),
        ("search", {"query": "q"}),
    ]


def test_web_flash_normalize_does_not_mutate_arguments() -> None:
    kwargs = {"search": {"query": "q"}, "max_results": 3, "url": None}
    action, inputs = web_flash.normalize_web_action(kwargs)

    assert (action, inputs) == ("search", {"query": "q", "max_results": 3})
    assert kwargs == {"search": {"query": "q"}, "max_results": 3, "url": None}


def test_web_flash_normalize_is_identical_for_raw_and_schema_filled_args() -> None:
    """The permission projection sees the raw model arguments, the dispatcher
    sees SchemaUtils-filled kwargs (``None`` for every absent shortcut). Both must
    normalise to the same action, otherwise a call is denied or routed
    differently depending on which path looks at it."""
    schema = web_flash._input_params("cn")
    for raw in (
        {"url": "https://example.com"},
        {"query": "q", "max_results": 8},
        {"url": "https://example.com", "use_cache": False, "max_chars": 20000},
    ):
        filled = SchemaUtils.format_with_schema(raw, schema)
        assert web_flash.normalize_web_action(filled) == web_flash.normalize_web_action(raw)
    # Nothing written at all is not an action.
    filled_without_url = SchemaUtils.format_with_schema({}, schema)
    with pytest.raises(ValueError, match="exactly one web action object"):
        web_flash.normalize_web_action(filled_without_url)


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
async def test_web_flash_explicit_flattened_max_results_reaches_backend(monkeypatch) -> None:
    """Regression (PR review R2): the real backend resolves ``max_results=None``
    from configuration (``web_search.max_results``, which may be 3 or 20, not
    8). A flattened ``max_results=8`` therefore must reach the backend as 8 and
    never be dropped as "equals the schema default"; only an absent value is
    ``None``. Full path: LocalFunction.invoke -> SchemaUtils -> web_flash ->
    JiuwenHarnessWebSearchTool -> web_search_impl -> run_web_search."""
    seen: list[int | None] = []

    async def fake_run(query, *, max_results=None, **_kwargs):
        seen.append(max_results)
        return "ok"

    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.tools.web_search.tool.run_web_search",
        fake_run,
    )
    tool = web_flash.build_web_flash_tool(agent_id="agent", language="cn")

    await tool.invoke({"query": "explicit eight", "max_results": 8})
    await tool.invoke({"search": {"query": "nested eight", "max_results": 8}})
    await tool.invoke({"query": "implicit"})
    await tool.invoke({"search": {"query": "nested implicit"}})

    assert seen == [8, 8, None, None]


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
    """Behaviour seen in OfficeAce 1.10.0: the model emitted only ``call_goal``;
    after the harness strips it the tool receives ``{}``, which must fail
    loudly instead of silently picking an action. (Not a regression guard for
    this change - the baseline rejects ``{}`` the same way; the guard for the
    root cause is ``test_web_flash_schema_with_injected_call_goal_accepts_goal_plus_action``.)"""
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
