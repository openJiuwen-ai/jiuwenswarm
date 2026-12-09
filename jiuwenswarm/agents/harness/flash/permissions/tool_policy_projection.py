# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Describe the operations hidden by Flash tool cards; never decide permissions."""

from dataclasses import dataclass
from typing import Any

from jiuwenswarm.common.tool_display import extract_call_goal

from ..tools.todo_arguments import parse_todo_operation


@dataclass(frozen=True)
class Operation:
    name: str
    args: dict[str, Any]
    explicit: bool = False


CRON_OPERATIONS = {
    "list": "cron_list_jobs",
    "get": "cron_get_job",
    "preview": "cron_preview_job",
    "add": "cron_create_job",
    "update": "cron_update_job",
    "remove": "cron_delete_job",
    "toggle": "cron_toggle_job",
    "status": "cron_flash.status",
    "run": "cron_flash.run",
    "wake": "cron_flash.wake",
}


def is_projected(name: str, args: dict) -> bool:
    return name in {"web_flash", "cron_flash", "todo"} or (
        name == "read_file" and "file_paths" in args
    )


def _configured_search_providers(config: dict) -> tuple[str, ...]:
    """Legacy search provider boundaries that appear in the policy.

    The merged search (and the image search, which runs on the same paid/free
    provider chains) can fall back between paid and free sources, so a policy
    that names one of these providers must keep applying to it.
    """
    configured = []
    for provider in ("mcp_paid_search", "mcp_free_search"):
        if provider in config.get("tools", {}):
            configured.append(provider)
            continue
        rules = [rule for rule in config.get("rules", []) if isinstance(rule, dict)]
        if any(provider in rule.get("tools", []) for rule in rules):
            configured.append(provider)
    return tuple(configured)


def project_operations(name: str, args: dict, config: dict) -> list[Operation]:
    """Return every operation that must pass before the outer tool executes."""
    _, args = extract_call_goal(args)
    if name == "web_flash":
        # Same normalisation as the tool dispatcher (nested action objects and
        # flattened shortcuts such as {"query": ..., "max_results": 8}), so a
        # call the tool would execute is projected here instead of being denied
        # as an invalid action. Lazy import: web_flash pulls the harness web
        # tools and must not become an import-time dependency of permissions.
        from ..tools.web_arguments import WebFlashArgumentError
        from ..tools.web_flash import normalize_web_action

        action, inner = normalize_web_action(args)
        if action == "images":
            # ``images`` runs the same image channel as the harness
            # ``web_image_search`` tool (search + download), so it is a
            # projected operation like search/fetch, not an invalid action. It
            # also goes through the web search backends, so a ``web_search``
            # deny must block it as well (strongest decision wins). Image search
            # runs on the same paid/free provider chains as search (and falls
            # back between them), so an explicitly configured legacy provider
            # boundary applies to it exactly like it does to ``search``.
            return [
                Operation("web_image_search", dict(inner)),
                Operation("web_search", {"query": inner.get("query")}),
            ] + [Operation(provider, dict(inner)) for provider in _configured_search_providers(config)]
        if (
            action not in {"search", "fetch"}
            or not isinstance(inner, dict)
            or not inner
        ):
            raise WebFlashArgumentError("invalid web action")
        if action == "search":
            operations = [Operation("web_search", dict(inner))]
            # The merged default search can fall back between paid/free sources.
            # Preserve explicitly configured legacy provider boundaries as well.
            for provider in _configured_search_providers(config):
                operations.append(Operation(provider, dict(inner)))
            return operations
        urls = inner.get("url")
        if (
            not isinstance(urls, list)
            or not urls
            or not all(isinstance(u, str) and u.strip() for u in urls)
        ):
            raise WebFlashArgumentError("fetch requires a non-empty URL list")
        return [Operation("mcp_fetch_webpage", {**inner, "url": url}) for url in urls]

    if name == "cron_flash":
        from jiuwenswarm.agents.harness.flash.tools.cron_flash import (
            _detect_action,
            _translate_to_native,
        )

        action = _detect_action(args)
        if action not in CRON_OPERATIONS:
            raise ValueError("invalid cron action")
        inner = dict(args[action])
        if action == "add":
            inner = _translate_to_native(inner, is_update=False, context=None)
        elif action == "update":
            job_id = inner.pop("job_id", None)
            inner = {
                "job_id": job_id,
                **_translate_to_native(inner, is_update=True, context=None),
            }
        return [
            Operation(
                CRON_OPERATIONS[action], inner, action in {"run", "wake", "status"}
            )
        ]

    if name == "todo":
        action, modify = parse_todo_operation(args)
        inner = {k: v for k, v in args.items() if k != "action"}
        if action != "modify":
            return [Operation(f"todo_{action}", inner)]
        inner.pop("modify_action", None)
        operations = [Operation("todo_modify", {"action": modify, **inner})]
        names = set()
        if modify in {"append", "insert_before", "insert_after"}:
            names.add("todo_insert")
        if modify in {"delete", "cancel"}:
            names.add("todo_remove")
        if modify == "update" and any(
            isinstance(item, dict) and item.get("status") == "completed"
            for item in inner.get("todos", [])
        ):
            names.add("todo_complete")
        operations.extend(
            Operation(key, {"action": modify, **inner}) for key in sorted(names)
        )
        return operations

    if name == "read_file" and "file_paths" in args:
        paths = args["file_paths"]
        if args.get("file_path") or not isinstance(paths, list):
            raise ValueError("read_file requires 1–10 unambiguous file_paths")
        if not 1 <= len(paths) <= 10 or not all(
            isinstance(path, str) and path.strip() for path in paths
        ):
            raise ValueError("read_file requires 1–10 unambiguous file_paths")
        return [Operation("read_file", {"file_path": path}) for path in paths]
    return []
