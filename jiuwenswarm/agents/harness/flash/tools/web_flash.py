# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Flash-only web tool combining search and webpage fetch behind one card."""

from __future__ import annotations

from functools import lru_cache
from typing import Any

from jsonschema import Draft202012Validator
from openjiuwen.core.foundation.tool import LocalFunction, ToolCard
from openjiuwen.harness.tools.base_tool import ToolOutput

from jiuwenswarm.agents.harness.common.tools.harness_named_web_tools import (
    JiuwenHarnessFetchWebpageTool,
)
from jiuwenswarm.agents.harness.common.tools.web_search.harness import (
    JiuwenHarnessWebSearchTool,
)
from jiuwenswarm.agents.harness.common.tools.web_search.constants import (
    KNOWN_PAID_PROVIDERS,
)
from jiuwenswarm.agents.harness.common.tools.web_search.image_search import (
    search_images,
)

from .web_arguments import WebFlashArgumentError


def _description(language: str) -> str:
    if language == "en":
        return (
            "Web tool for Flash mode. Fill exactly one action object: search returns "
            "URLs and snippets; fetch retrieves the full text of one or more webpages; "
            "images searches the web and downloads candidate images to local paths for "
            "image/PPT tools. "
            "Usually search first, then fetch relevant result pages, and call images "
            "when the task needs real pictures. "
            'Arguments example: {"search": {"query": "...", "max_results": 8}}. '
            "The search fields (query, max_results, search_source) and the fetch fields "
            "(url, max_chars, timeout_seconds, use_cache) may also be written directly at "
            'the top level (e.g. {"query": "...", "max_results": 8} or {"url": "https://..."}); '
            "a top-level query always means search; images has no top-level shortcuts. "
            'A bare value is also accepted: {"search": "query words"}, {"fetch": "https://..."} '
            'or {"images": "what to find"}. '
            "Every call is still exactly one action."
        )
    return (
        "Flash 模式联网工具。只填一个操作对象：search 返回 URL 和摘要；"
        "fetch 抓取一个或多个网页的正文；images 联网检索并把配图下载到本地，"
        "返回本地路径供图片工具与 PPT 配图使用。"
        "通常先搜索，再抓取相关结果页；需要真实图片时调用 images。"
        "用户明确指定搜索引擎时，请在 search 中填写 search_source。"
        '参数示例：{"search": {"query": "...", "max_results": 8}}。'
        "search 的字段（query、max_results、search_source）和 fetch 的字段"
        "（url、max_chars、timeout_seconds、use_cache）也允许直接写在顶层"
        '（如 {"query": "...", "max_results": 8} 或 {"url": "https://..."}）；'
        "顶层 query 一律表示 search；images 没有顶层快捷字段。"
        '也接受直接写值：{"search": "查询词"}、{"fetch": "https://..."} 或 {"images": "要找的图"}。'
        "每次调用仍然只能是一个操作。"
    )


def _nested_action_schemas(language: str) -> dict[str, dict[str, Any]]:
    """Strict nested object schema of each action, keyed by action name.

    ``_input_params`` publishes these as the first ``anyOf`` branch of the
    action property; ``normalize_web_action`` validates the normalised inputs
    against the same schema (``_nested_validator``) so the runtime enforces
    what the published nested branch declares.
    """
    if language == "en":
        search_desc = (
            "Search the web. Set search_source when the user explicitly requests "
            "a specific search engine; otherwise omit it for automatic selection."
        )
        query_desc = "Search query."
        search_source_desc = (
            "Optional explicit search engine, e.g. bocha, petal, tavily. "
            "Omit when the user does not request a specific engine."
        )
        fetch_desc = "Fetch full text from one or more webpage URLs."
        urls_desc = "One or more webpage URLs."
        images_desc = (
            "Search the web for images and download the best candidates to local paths "
            "for downstream tools."
        )
        images_query_desc = "What kind of image to find, e.g. 'Huawei campus signing ceremony'."
    else:
        search_desc = (
            "联网搜索；用户明确指定搜索引擎时填写 search_source，"
            "未指定时省略并由系统自动选择。"
        )
        query_desc = "搜索查询。查询当前信息时应使用当前年份或日期。"
        search_source_desc = (
            "可选。用户明确指定的搜索引擎，如 bocha、petal、tavily；"
            "未指定时省略，由系统自动选择。"
        )
        fetch_desc = "抓取一个或多个网页的正文。"
        urls_desc = "一个或多个网页 URL。"
        images_desc = (
            "联网检索图片，把最合适的候选图下载到本地；"
            "返回本地文件路径，供图片理解与 PPT 配图等后续工具使用。"
        )
        images_query_desc = "要找什么图，例如「华为东南大学 签约 现场」。"

    search = {
        "type": "object",
        "properties": {
            "search": {
                "type": "object",
                "description": search_desc,
                "properties": {
                    "query": {
                        "type": "string",
                        "minLength": 1,
                        "description": query_desc,
                    },
                    "search_source": {
                        "type": "string",
                        "enum": sorted(KNOWN_PAID_PROVIDERS),
                        "description": search_source_desc,
                    },
                    "max_results": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 20,
                        "default": 8,
                    },
                },
                "required": ["query"],
                "additionalProperties": False,
            },
        },
        "required": ["search"],
        "additionalProperties": False,
    }
    fetch = {
        "type": "object",
        "properties": {
            "fetch": {
                "type": "object",
                "description": fetch_desc,
                "properties": {
                    "url": {
                        "type": "array",
                        "items": {"type": "string", "minLength": 1},
                        "minItems": 1,
                        "description": urls_desc,
                    },
                    "max_chars": {"type": "integer", "minimum": 0, "default": 20000},
                    "timeout_seconds": {"type": "integer", "minimum": 1, "default": 45},
                    "use_cache": {"type": "boolean", "default": True},
                },
                "required": ["url"],
                "additionalProperties": False,
            },
        },
        "required": ["fetch"],
        "additionalProperties": False,
    }
    images = {
        "type": "object",
        "properties": {
            "images": {
                "type": "object",
                "description": images_desc,
                "properties": {
                    "query": {"type": "string", "minLength": 1, "description": images_query_desc},
                    "max_images": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 8,
                        "default": 6,
                    },
                    "max_pages": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 5,
                        "default": 3,
                    },
                    "search_mode": {
                        "type": "string",
                        "enum": ["default", "paid", "free"],
                    },
                    "output_dir": {
                        "type": "string",
                        "description": (
                            "保存目录（可选）。传入已有的工作目录时，图片会直接落到该目录；"
                            "不传则使用默认的检索图片目录。"
                        ),
                    },
                },
                "required": ["query"],
                "additionalProperties": False,
            },
        },
        "required": ["images"],
        "additionalProperties": False,
    }
    return {
        "search": search["properties"]["search"],
        "fetch": fetch["properties"]["fetch"],
        "images": images["properties"]["images"],
    }


def _input_params(language: str) -> dict[str, Any]:
    nested = _nested_action_schemas(language)
    query_desc = nested["search"]["properties"]["query"]["description"]
    search_source_desc = nested["search"]["properties"]["search_source"]["description"]
    urls_desc = nested["fetch"]["properties"]["url"]["description"]
    # Models also write the action value directly ({"search": "query words"}),
    # so each action accepts its object form or a bare shorthand value. The
    # nested object form stays strict (``additionalProperties: false``).
    bare_string = {"type": "string", "minLength": 1, "pattern": r"\S"}
    return {
        "type": "object",
        "description": _description(language),
        "properties": {
            "search": _object_or_bare(
                nested["search"],
                bare_string,
                "Shorthand for search: the query text.",
            ),
            "fetch": _object_or_bare(
                nested["fetch"],
                {
                    "anyOf": [
                        bare_string,
                        {
                            "type": "array",
                            "items": {"type": "string", "minLength": 1},
                            "minItems": 1,
                        },
                    ]
                },
                "Shorthand for fetch: one URL or a list of URLs.",
            ),
            "images": _object_or_bare(
                nested["images"],
                bare_string,
                "Shorthand for images: what kind of image to find.",
            ),
            # Flattened shortcuts: models frequently write the search/fetch
            # fields at the top level instead of nesting them. Without these
            # keys ``additionalProperties: false`` rejects the call before it
            # reaches the tool (pydantic ``extra_forbidden``). They are
            # normalised back into the nested action in ``normalize_web_action``.
            # They deliberately carry NO ``default``: SchemaUtils fills every
            # top-level property before ``_invoke`` (schema default when
            # present, ``None`` otherwise) and the dispatcher must be able to
            # tell "the model wrote max_results=8" from "absent" - the backend
            # default is configuration-driven and may differ from 8.
            "query": _shortcut(
                nested["search"]["properties"]["query"],
                f"{query_desc} (shorthand for search.query)",
            ),
            "max_results": _shortcut(
                nested["search"]["properties"]["max_results"],
                "Max search results (shorthand for search.max_results).",
            ),
            "search_source": _shortcut(
                nested["search"]["properties"]["search_source"],
                f"{search_source_desc} (shorthand for search.search_source).",
            ),
            "url": {
                "type": ["string", "array"],
                "items": {"type": "string", "minLength": 1},
                "minItems": 1,
                "description": f"{urls_desc} (shorthand for fetch.url; one URL or a list).",
            },
            "max_chars": _shortcut(
                nested["fetch"]["properties"]["max_chars"],
                "Max chars per page (shorthand for fetch.max_chars).",
            ),
            "timeout_seconds": _shortcut(
                nested["fetch"]["properties"]["timeout_seconds"],
                "Fetch timeout in seconds (shorthand for fetch.timeout_seconds).",
            ),
            "use_cache": _shortcut(
                nested["fetch"]["properties"]["use_cache"],
                "Whether cached page text may be used (shorthand for fetch.use_cache).",
            ),
        },
        # "Exactly one action" is enforced at runtime by ``normalize_web_action``:
        # a top-level ``maxProperties`` would clash with the injected optional
        # ``call_goal`` and with the flattened shortcuts above.
        "minProperties": 1,
        "additionalProperties": False,
    }


def _shortcut(field: dict[str, Any], description: str) -> dict[str, Any]:
    """Top-level copy of a nested action field, without its ``default``.

    See ``_input_params``: the dispatcher tells "written" from "absent" by
    ``None`` (what SchemaUtils fills for an optional property without a
    default), so the shortcut must not declare one.
    """
    shortcut = {key: value for key, value in field.items() if key != "default"}
    shortcut["description"] = description
    return shortcut


def _object_or_bare(
    action_schema: dict[str, Any], bare_schema: dict[str, Any], bare_description: str
) -> dict[str, Any]:
    """Let an action be a nested object or a bare shorthand value.

    ``anyOf`` keeps the nested object as strict as before while letting
    ``{"search": "query words"}`` pass schema validation. SchemaUtils builds its
    pydantic model from ``type``; a property without ``type`` becomes ``Any``,
    so the value reaches ``normalize_web_action`` untouched.
    """
    return {
        "description": action_schema["description"],
        "anyOf": [
            action_schema,
            {**bare_schema, "description": bare_description},
        ],
    }


_SEARCH_SHORTCUTS = ("query", "max_results", "search_source")
_FETCH_SHORTCUTS = ("url", "max_chars", "timeout_seconds", "use_cache")
_SHORTCUTS = {"search": _SEARCH_SHORTCUTS, "fetch": _FETCH_SHORTCUTS}
# Field a bare action value fills in: {"search": "q"} -> {"search": {"query": "q"}}.
_BARE_FIELD = {"search": "query", "fetch": "url", "images": "query"}


def _is_bare_url_list(value: Any) -> bool:
    """``True`` for a non-empty list of non-blank URLs (the bare ``fetch`` list form)."""
    if not isinstance(value, list) or not value:
        return False
    return all(isinstance(item, str) and item.strip() for item in value)


@lru_cache(maxsize=1)
def _nested_validators() -> dict[str, Draft202012Validator]:
    """Validators for the strict nested object schema of each action.

    Descriptions do not take part in validation, so the ``en`` schema is used.
    """
    return {
        name: Draft202012Validator(schema)
        for name, schema in _nested_action_schemas("en").items()
    }


def _validate_nested_inputs(action: str, inputs: dict[str, Any]) -> None:
    """Reject a nested action object the published nested schema does not allow.

    agent-core validates tool arguments with jsonschema and falls back to a
    pydantic model whose nested objects accept extra keys, so a malformed
    nested value (``{"search": {"query": "q", "bogus": 1}}``, a missing
    ``query``, an out-of-range ``max_results``) would otherwise reach the web
    backends unchanged. Report it as an argument error the model can fix.
    """
    error = next(_nested_validators()[action].iter_errors(inputs), None)
    if error is None:
        return
    path = ".".join(str(part) for part in error.absolute_path)
    raise WebFlashArgumentError(
        f"{action}.{path}: {error.message}" if path else f"{action}: {error.message}",
        example=_EXAMPLES[action],
    )


_EXAMPLES = {
    "search": '{"search": {"query": "...", "max_results": 8}}',
    "fetch": '{"fetch": {"url": ["https://..."]}}',
    "images": '{"images": {"query": "..."}}',
}


def _flattened_action(
    action: str, kwargs: dict[str, Any], *, merge_into_nested: bool
) -> dict[str, Any] | None:
    """Return the flattened shortcut fields of ``action``, or ``None`` if absent.

    Flattened shortcuts on their own only form an action when the *identifying*
    field is present (``query`` for search, ``url`` for fetch). SchemaUtils fills
    every top-level property with ``None`` before ``_invoke`` when the model did
    not write it (the shortcuts declare no schema default, so a non-``None``
    value is exactly "the model wrote it"). A filled-in ``max_results=8`` alone
    must not be read as an action. This keeps the dispatcher (schema-filled
    kwargs) and the permission projection (raw model arguments) on identical
    inputs.

    When the identifying field is absent but other shortcut keys are present,
    the fields are only meaningful if a nested object of the same action exists
    (``merge_into_nested``); they are merged into it instead of being dropped.
    """
    fields = {
        key: kwargs[key]
        for key in _SHORTCUTS[action]
        if kwargs.get(key) is not None
    }
    identifying = "query" if action == "search" else "url"
    if action == "search":
        identified = isinstance(fields.get("query"), str) and bool(fields["query"].strip())
    else:
        url = fields.get("url")
        if isinstance(url, str) and url.strip():
            identified = True
            fields["url"] = [url]
        else:
            identified = isinstance(url, list) and bool(url)
    if not identified:
        fields.pop(identifying, None)
        if not merge_into_nested or not fields:
            return None
        return fields
    return fields


def normalize_web_action(kwargs: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """Normalise nested action objects and flattened shortcuts to ``(action, inputs)``.

    Shared by the tool dispatcher (``_invoke``) and the Flash permission
    projection (``tool_policy_projection.project_operations``), so both see the
    same action for the same arguments. ``kwargs`` is never mutated.

    Rules:
    - A nested object (``search`` / ``fetch`` / ``images``) is an action.
    - A bare value for the same keys is shorthand for the identifying field
      (``{"search": "q"}`` -> ``{"query": "q"}``, ``{"fetch": "u"}`` ->
      ``{"url": ["u"]}``).
    - Flattened shortcuts identify an action by ``query`` (search) or ``url``
      (fetch); ``images`` has no shortcuts.
    - Nested + flattened shortcuts of the *same* action are merged: the
      shortcuts only fill keys the nested object does not carry, so nothing the
      model wrote is silently dropped and explicit nested values always win.
    - Nested + flattened shortcuts of a *different* action, or two actions,
      are ambiguous.
    - Exactly one action is required, otherwise ``WebFlashArgumentError``.
    - The nested object must satisfy the published nested schema (``query``
      required, no extra keys, declared ranges), otherwise
      ``WebFlashArgumentError``. A nested ``fetch.url`` string is accepted as
      a one-element list, like the bare form.
    """
    actions: dict[str, dict[str, Any]] = {
        name: dict(kwargs[name])
        for name in ("search", "fetch", "images")
        if isinstance(kwargs.get(name), dict)
    }
    for name, field in _BARE_FIELD.items():
        value = kwargs.get(name)
        if isinstance(value, str) and value.strip():
            actions[name] = {field: [value] if field == "url" else value}
        elif field == "url" and _is_bare_url_list(value):
            actions[name] = {field: list(value)}
    for name in ("search", "fetch"):
        fields = _flattened_action(name, kwargs, merge_into_nested=name in actions)
        if fields is None:
            continue
        if name in actions:
            for key, value in fields.items():
                if actions[name].get(key) is None:
                    actions[name][key] = value
        else:
            actions[name] = fields
    if len(actions) != 1:
        raise WebFlashArgumentError(
            "fill exactly one web action object: search, fetch or images"
        )
    action, inputs = next(iter(actions.items()))
    if not inputs:
        raise WebFlashArgumentError(f"{action} must be a non-empty object")
    if action == "fetch" and isinstance(inputs.get("url"), str):
        inputs = {**inputs, "url": [inputs["url"]]}
    _validate_nested_inputs(action, inputs)
    return action, inputs


def build_web_flash_tool(
    *,
    agent_id: str | None,
    language: str = "cn",
    cache: Any | None = None,
) -> LocalFunction:
    """Build the Flash-only card while reusing the mainline web backends."""
    search_tool = JiuwenHarnessWebSearchTool(
        language=language,
        agent_id=agent_id,
        cache=cache,
    )
    fetch_tool = JiuwenHarnessFetchWebpageTool(
        language=language,
        agent_id=agent_id,
        cache=cache,
    )

    async def _invoke(**kwargs: Any) -> Any:
        action, inputs = normalize_web_action(kwargs)
        if action == "search":
            return await search_tool.invoke(inputs)
        if action == "fetch":
            return await fetch_tool.invoke(inputs)
        return await _invoke_images(inputs, cache=cache)

    async def _invoke_images(inputs: dict[str, Any], *, cache: Any | None) -> ToolOutput:
        outcome = await search_images(
            str(inputs.get("query") or "").strip(),
            max_images=inputs.get("max_images"),
            max_pages=inputs.get("max_pages"),
            search_mode=str(inputs.get("search_mode") or "default"),
            cache=cache,
            output_dir=inputs.get("output_dir"),
        )
        payload = outcome.as_dict()
        data = {
            "content": outcome.to_content(),
            "images": payload["images"],
            "stats": payload["stats"],
        }
        if outcome.error:
            return ToolOutput(success=False, error=outcome.error, data=data)
        return ToolOutput(success=True, data=data)

    suffix = (agent_id or "merged").strip() or "merged"
    card = ToolCard(
        id=f"web_flash_{suffix}",
        name="web_flash",
        description=_description(language),
        input_params=_input_params(language),
    )
    return LocalFunction(card=card, func=_invoke)


__all__ = ["WebFlashArgumentError", "build_web_flash_tool", "normalize_web_action"]
