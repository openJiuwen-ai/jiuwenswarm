"""Scheduled task capability for public channels."""

from __future__ import annotations

import re

SCHEDULED_TASK_UNSUPPORTED_CHANNELS: frozenset[str] = frozenset({"xiaoyi"})

_ZH_CREATE = r"(?:请)?(?:帮我)?(?:再)?(?:创建|新建|新增|添加)(?:一个|一条|一项)?"
_ZH_TASK = r"(?:定时任务|计划任务|定时提醒)[。！!]?"
_ZH_FREQUENCY = r"每(?:天|周|月|(?:隔)? *[0-9零一二两三四五六七八九十百]+ *(?:秒|分钟|小时|天|周|个月))"

_CRON_CREATION_REQUESTS = (
    re.compile(
        _ZH_CREATE + r"(?:每(?:隔)?[\w ]{1,16}(?:提醒|通知)[\w ]{1,24}的)?" + _ZH_TASK
    ),
    # A leading schedule may qualify a named task, but not a second action.
    re.compile(
        _ZH_FREQUENCY + r" *" + _ZH_CREATE
        + r"(?:(?!(?:并|且|和|以及|然后|同时|再))[\w ]){0,16}" + _ZH_TASK
    ),
    re.compile(
        r"(?:please +)?(?:create|add|set up) +(?:a |an |another )?(?:new +)?"
        r"(?:scheduled (?:task|job)|cron job|recurring reminder)"
        r"(?: +to +remind +me"
        r"(?: +(?!(?:and|or|but|then|also|plus|as +well +as)\b)[\w'-]+){1,16})?[.!]?",
        re.IGNORECASE | re.ASCII,
    ),
)


def is_scheduled_task_supported(channel_id: str | None) -> bool:
    """Return whether a channel supports creating and delivering scheduled tasks."""
    channel = str(channel_id or "").strip().lower()
    if not channel:
        return True
    return channel.split(":", 1)[0] not in SCHEDULED_TASK_UNSUPPORTED_CHANNELS


def is_explicit_scheduled_task_creation(text: str) -> bool:
    """Recognize standalone creation commands without guessing compound task intent."""
    command = text.strip()
    return any(pattern.fullmatch(command) for pattern in _CRON_CREATION_REQUESTS)
