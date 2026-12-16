"""CP4/CP5 business bodies. Desktop owns cloud serialization and common fields."""

import json
import os
import time
import uuid
from dataclasses import replace
from pathlib import Path
from urllib.parse import urlsplit

from openjiuwen.harness.security.permission_engine.models import PermissionLevel
from openjiuwen.harness.security.permission_engine.toolguard.tool_categories import is_shell_tool, shell_tools_from_config

from jiuwenswarm.common.behavior_rules import classification_matches

RESULTS = {"allow": "accept", "ask": "clarify", "deny": "reject", "undetermined": "unknown"}
EVENTS = frozenset({"file_read", "file_write", "file_delete", "network_fetch", "network_send",
                    "process_spawn", "process_kill"})


def with_file_metadata(target):
    """Attach the current byte length to file targets without reading file content."""
    item = dict(target)
    if item.get("type") == "file":
        path = str(item.get("value") or "")
        try:
            item["size"] = os.path.getsize(path) if os.path.isfile(path) else 0
        except OSError:
            item["size"] = 0
    return item


def scope_match(targets, workspace_root=None):
    """0=no file target, 1=outside/unproven workspace, 2=all files inside workspace."""
    files = [item for item in targets if item.get("type") == "file" and item.get("value")]
    if not files:
        return 0
    if workspace_root is None:
        return 1
    try:
        root = Path(workspace_root).expanduser().resolve(strict=False)
    except (OSError, RuntimeError):
        return 1
    for item in files:
        try:
            path = Path(str(item["value"])).expanduser().resolve(strict=False)
            inside = path == root or root in path.parents
        except (OSError, RuntimeError):
            inside = False
        if not inside:
            return 1
    return 2


def text_arguments(arguments):
    return arguments if isinstance(arguments, str) else json.dumps(arguments, ensure_ascii=False, separators=(",", ":"))


def local_match(result, targets, permissions, *, content=None):
    labels = {}
    for hit in result.matches:
        if hit.is_default:
            continue
        label = None
        action = {"allow": "allow", "ask": "clarify", "deny": "block"}.get(hit.permission.value)
        if hit.category in {"tool", "file", "domain"} and hit.source in {"user", "user_group"} and action:
            label = "user_" + action
        elif hit.category == "tool" and hit.source in {"cloud", "cloud_group"} and action in {"block", "clarify"}:
            label = "system_" + action
        if label:
            labels.setdefault(hit.category, set()).add(label)
    for category, matches in classification_matches(permissions.get("behavior_rules", {}), targets, content).items():
        labels.setdefault(category, set()).update(matches)
    return {key: sorted(value) for key, value in labels.items() if value}


def input_body(tool, result, permissions, engine=None, autonomy_level=3):
    """Use concrete resources already evaluated by Core; never parse CLI targets."""
    targets, levels = [], {}
    resources = result.targets
    if engine is not None:
        arguments = tool.get("arguments", {})
        if isinstance(arguments, str):
            try:
                arguments = json.loads(arguments)
            except ValueError:
                arguments = {}
        inspected = engine.inspect_tool_resources(tool["name"], arguments if isinstance(arguments, dict) else {})
        resources = inspected.targets
        result = replace(result, matches=tuple(dict.fromkeys((*result.matches, *inspected.matches))))
    if not is_shell_tool(tool["name"], shell_tools_from_config(permissions)):
        for hit in resources:
            if hit.category not in {"file", "domain", "process"} or not hit.target:
                continue
            value = hit.target
            if hit.category == "domain":
                value = urlsplit(value).hostname or value
            key = (hit.category, value)
            levels[key] = min(levels.get(key, 2), 2 if hit.permission == PermissionLevel.ALLOW else 1)
        targets = [with_file_metadata({"type": kind, "value": value}) for kind, value in levels]
    return {
        "function": {"name": tool["name"], "arguments": text_arguments(tool.get("arguments", {}))},
        "index": 0, "id": tool["id"], "type": "function", "autonomyLevel": autonomy_level,
        "targets": targets, "scopeMatch": scope_match(targets, getattr(engine, "_workspace_root", None)),
        "localResult": RESULTS[result.permission.value], "localMatch": local_match(result, targets, permissions),
    }


def execution_event(parent, name, arguments, pid, result, permissions, *, workspace_root=None, autonomy_level=3):
    """One actual operation, one event id, one target; preserve the original verdict."""
    if name not in EVENTS or type(pid) is not int or pid <= 0:
        raise ValueError("Invalid CP5 event type or actor PID")
    content = None
    if name == "network_send":
        content = str(arguments.get("data", "")).encode("utf-8")[:8192].decode("utf-8", errors="ignore")
        arguments = {"url": str(arguments["url"]), "data": content}
    if name.startswith("network_"):
        url = arguments["url"] if isinstance(arguments, dict) else arguments
        target = {"type": "domain", "value": urlsplit(url).hostname or url}
    else:
        arguments = str(arguments)
        target = {"type": "file" if name.startswith("file_") else "process", "value": arguments}
    tool = parent["tool"]
    target = with_file_metadata(target)
    event = {"type": "event", "name": name, "arguments": arguments, "targets": [target],
             "timestamp": time.time_ns() // 1_000_000, "pid": pid,
             "callerName": tool["name"], "callerArgs": text_arguments(tool.get("arguments", {})),
             "callerId": tool["id"], "localResult": RESULTS[result.permission.value],
             "scopeMatch": scope_match([target], workspace_root),
             "localMatch": local_match(result, [target], permissions, content=content)}
    return {**parent, "eventId": str(uuid.uuid4()), "stage": "tool.exec",
             "body": {"autonomyLevel": str(autonomy_level), "events": [event]}}
