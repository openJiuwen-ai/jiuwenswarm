# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Compatibility for Windows paths in YAML logging settings."""

import re
from collections.abc import Iterator

import yaml

_WINDOWS_PATH = re.compile(
    r'(?<!\\)"(?:(?:[A-Za-z]:|\.\.?|~)\\(?!\\)|\\\\[^\\/"\r\n]+\\(?!\\))[^"\r\n]*"'
)
_BACKSLASHES = re.compile(r"\\+")


def _mapping_items(node: yaml.Node) -> Iterator[tuple[str, yaml.Node]]:
    if isinstance(node, yaml.MappingNode):
        for key, value in node.value:
            if isinstance(key, yaml.ScalarNode) and key.tag == "tag:yaml.org,2002:str":
                yield key.value, value


def _log_dir_nodes(root: yaml.Node) -> Iterator[yaml.Node]:
    for key, logging in _mapping_items(root):
        if key != "logging":
            continue
        for name, value in _mapping_items(logging):
            if name == "unified_dir":
                yield value
            else:
                for setting, directory in _mapping_items(value):
                    if setting == "dir":
                        yield directory


def _escape_path(path: str) -> str:
    # A bare backslash in this spelling is a path separator, even before uXXXX.
    # Keep already paired separators and complete any odd run.
    escaped = _BACKSLASHES.sub(lambda run: run[0] + "\\" * (len(run[0]) % 2), path)
    # A raw UNC path starts with two backslashes before the server name.
    if path.startswith('"' + "\\" * 2):
        escaped = '"' + "\\" * 2 + escaped[1:]
    return escaped


def normalize_logging_paths_yaml(content: str) -> str:
    """Escape Windows prefixes written with bare separators in logging paths.

    A doubled first separator denotes standard YAML and keeps its escapes.
    Use that spelling for paths that contain YAML escapes such as Unicode.
    """
    if "logging" not in content:
        return content

    candidates = {}
    for match in _WINDOWS_PATH.finditer(content):
        escaped = _escape_path(match[0])
        if escaped != match[0]:
            candidates[match.end()] = (match.start(), escaped)
    if not candidates:
        return content

    # Mask the candidate backslashes without moving any character offsets.
    # Use the YAML mapping to identify directory values, including flow
    # mappings, without mistaking comments or multiline strings for settings.
    parts = []
    cursor = 0
    for end, (start, _) in candidates.items():
        parts.extend((content[cursor:start], content[start:end].replace("\\", "/")))
        cursor = end
    parts.append(content[cursor:])
    # libyaml drops a leading BOM before counting offsets.
    masked = "".join(parts)
    loader = yaml.SafeLoader if content.startswith("\ufeff") else getattr(yaml, "CSafeLoader", yaml.SafeLoader)
    try:
        root = yaml.compose(masked, Loader=loader)
    except yaml.YAMLError:
        return content

    selected = {
        node.end_mark.index
        for node in _log_dir_nodes(root)
        if isinstance(node, yaml.ScalarNode) and node.style == '"' and node.tag == "tag:yaml.org,2002:str"
    }
    parts = []
    cursor = 0
    for end, (start, escaped) in candidates.items():
        if end in selected:
            parts.extend((content[cursor:start], escaped))
            cursor = end
    parts.append(content[cursor:])
    return "".join(parts)
