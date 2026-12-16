"""Normalized cloud classification rules; no production patterns are invented here."""

from functools import lru_cache
from fnmatch import fnmatchcase
import logging
import os

import regex

_FILE_LABELS = {"protected", "sensitive", "user_data"}
_CONTENT_LABELS = {"private_key", "id_card", "bank_card", "phone"}


@lru_cache(maxsize=512)
def _pattern(expression):
    return regex.compile(expression)


def validate_behavior_rules(section):
    """Internal v1 format, adapted by Desktop before trusted cloud-policy publish."""
    if not isinstance(section, dict) or set(section) - {"schema_version", "file", "content"}:
        raise ValueError("behavior_rules accepts schema_version/file/content")
    if type(section.get("schema_version")) is not int or section["schema_version"] != 1:
        raise ValueError("unsupported behavior_rules schema_version")
    for category, labels in (("file", _FILE_LABELS), ("content", _CONTENT_LABELS)):
        rules = section.get(category, [])
        if not isinstance(rules, list) or len(rules) > 256:
            raise ValueError("behavior_rules category requires at most 256 rules")
        ids = set()
        for rule in rules:
            if not isinstance(rule, dict) or set(rule) != {"id", "pattern", "label"}:
                raise ValueError("classification rule requires id/pattern/label")
            if (not isinstance(rule["id"], str) or not rule["id"] or rule["id"] in ids
                    or not isinstance(rule["label"], str) or rule["label"] not in labels
                    or not isinstance(rule["pattern"], str)
                    or not 0 < len(rule["pattern"]) <= 4096):
                raise ValueError("invalid classification rule")
            ids.add(rule["id"])
            if category == "content":
                try:
                    _pattern(rule["pattern"])
                except regex.error as exc:
                    raise ValueError("invalid classification regex") from exc
    return section


def classification_matches(section, targets, content=None):
    if not section:
        return {}
    matches = {"file": set(), "content": set()}
    for rule in section.get("file", []):
        pattern = os.path.normcase(rule["pattern"]).replace("\\", "/")
        if any(target["type"] == "file" and fnmatchcase(
                os.path.normcase(target["value"]).replace("\\", "/"), pattern) for target in targets):
            matches["file"].add(rule["label"])
    # Only a network_send caller supplies content. Input/body/output is not scanned here.
    if content is not None:
        for rule in section.get("content", []):
            try:
                if _pattern(rule["pattern"]).search(content, timeout=0.005):
                    matches["content"].add(rule["label"])
            except (TimeoutError, regex.error):
                logging.getLogger(__name__).warning("CP5 content rule skipped id=%s", rule["id"])
    return matches
