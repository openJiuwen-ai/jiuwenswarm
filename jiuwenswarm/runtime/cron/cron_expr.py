from __future__ import annotations

import math
import re
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

_MAX_YEARS_BETWEEN_MATCHES = 130
# 提前唤醒默认量：0 = 到点执行。任务没填这个数时用它。
_DEFAULT_WAKE_OFFSET_SECONDS = 0


def cron_field_count(expr: str) -> int:
    return len(str(expr or "").split())


def clamp_wake_offset_for_delay_seconds(
    wake_offset_seconds: Any,
    delay_seconds: float,
    *,
    default_when_missing: int = _DEFAULT_WAKE_OFFSET_SECONDS,
) -> int:
    """把提前唤醒的秒数缩小到不超过「离下次触发还剩多少秒」。

    只跑一次的任务如果提前量比剩余等待时间还大，唤醒时刻会落在过去，
    调度器会立刻误触发。delay 不是正数时直接返回 0（到点执行）。
    """
    delay = float(delay_seconds)
    if delay <= 0:
        return 0
    if wake_offset_seconds is None:
        requested = int(default_when_missing)
    else:
        try:
            requested = int(wake_offset_seconds)
        except (TypeError, ValueError):
            requested = int(default_when_missing)
    if requested < 0:
        requested = 0
    max_allowed = max(0, math.floor(delay))
    return min(requested, max_allowed)


def normalize_cron_expr(raw: str) -> str:
    """Normalize cron expression to 7-field Quartz format.

    5-field (minute hour day month dow) → prepend "0" (second) and append "*" (year).
    7-field is left unchanged.
    Other field counts raise ValueError.
    """
    s = str(raw or "").strip()
    n = cron_field_count(s)
    if n == 5:
        return f"0 {s} *"
    if n == 7:
        return s
    raise ValueError(
        f"cron_expr must have 5 or 7 fields, got {n} fields. "
        "5-field: minute hour day month dow. "
        "7-field (Quartz): second minute hour day month dow year."
    )


def iso_to_one_shot_cron(at_iso: str, *, timezone: str) -> tuple[str, str]:
    """Convert ISO8601 datetime into 7-field cron (Quartz format):
    second minute hour day month dow year, plus the timezone to evaluate it in.

    Returns ``(cron_expr, cron_timezone)``.  ``cron_timezone`` is normally the
    given ``timezone`` and the expression is the local wall clock.  When the
    instant falls in the hour repeated at a DST fall-back, that wall clock
    denotes two different instants while a cron expression can only name the
    first one, so the expression is rendered in UTC and ``cron_timezone`` is
    ``"UTC"``.  A one-shot job scheduled this way still fires at the exact
    instant the caller asked for.

    If the input has no timezone, interpret it in `timezone`.
    Reject local times that do not exist during a timezone transition, and
    local times that are ambiguous because they occur twice.
    """
    s = (at_iso or "").strip()
    if not s:
        raise ValueError("at_iso is empty")
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    dt = datetime.fromisoformat(s)
    tz = ZoneInfo(timezone)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz)
        # ZoneInfo allows imaginary wall times; do not silently shift a reminder.
        round_trip = dt.astimezone(UTC).astimezone(tz)
        if round_trip.replace(tzinfo=None) != dt.replace(tzinfo=None):
            raise ValueError(
                f"local time '{s}' does not exist in timezone '{timezone}'"
            )
        # Probing ambiguity only after the gap check: a nonexistent local time
        # also reports two different offsets for fold=0 and fold=1.
        if dt.replace(fold=0).utcoffset() != dt.replace(fold=1).utcoffset():
            raise ValueError(
                f"local time '{s}' is ambiguous in timezone '{timezone}': it "
                "occurs twice when daylight saving time ends; add an explicit "
                "UTC offset to choose one"
            )
    else:
        dt = dt.astimezone(tz)
    cron_timezone = timezone
    if dt.fold == 1:
        # The local wall clock cannot single out this second occurrence.
        dt = dt.astimezone(UTC)
        cron_timezone = "UTC"
    return (
        f"{dt.second} {dt.minute} {dt.hour} {dt.day} {dt.month} ? {dt.year}",
        cron_timezone,
    )


def _validation_base_datetime(normalized: str, timezone: str) -> datetime:
    """Pick a base instant that still validates fixed-year one-shot expressions.

    A fixed year in the past makes ``get_next(now)`` fail even though the
    expression is perfectly valid, so anchor validation at the earliest year
    the expression itself names.  Expressions with a wildcard year are
    validated from now.

    ``get_next()`` returns the first occurrence strictly after the base, so the
    anchor must sit one second before the first named year: an occurrence at
    ``00:00:00`` on January 1 (a typical New Year one-shot) would otherwise be
    skipped and rejected as never matching.
    """
    tz = ZoneInfo(timezone)
    fields = normalized.split()
    year_field = fields[6] if len(fields) >= 7 else "*"
    years = [
        int(token)
        for token in re.findall(r"\d+", year_field)
        if 1970 <= int(token) <= 2099
    ]
    if years:
        return datetime(min(years), 1, 1, tzinfo=tz) - timedelta(seconds=1)
    return datetime.now(tz=tz)


def validate_cron_expression(expr: str, *, timezone: str, check_calendar: bool = True) -> None:
    """Validate cron expression (5-field or 7-field Quartz format).

    5-field (minute hour day month dow) is auto-normalized to 7-field by prepending
    second=0 and appending year=*.

    Set check_calendar=False only when reading persisted legacy schedules.

    Syntax alone is not enough: ``croniter.is_valid`` accepts expressions that
    can never match a real calendar date (e.g. February 31), which then blows
    up the scheduler with ``CroniterBadDateError``.  Compute one occurrence to
    reject those up front.  Fixed-year one-shot expressions are anchored at
    their own year so a past schedule stays valid.
    """
    from croniter import croniter  # type: ignore

    raw = str(expr or "").strip()
    if not raw:
        raise ValueError("cron_expr is empty")

    normalized = normalize_cron_expr(raw)

    # Use second_at_beginning=True for Quartz 7-field format
    if not croniter.is_valid(normalized, second_at_beginning=True):
        raise ValueError(f"invalid cron expression: '{raw}'")
    if not check_calendar:
        ZoneInfo(timezone)
        return
    base_dt = _validation_base_datetime(normalized, timezone)
    try:
        croniter(
            normalized,
            base_dt,
            second_at_beginning=True,
            max_years_between_matches=_MAX_YEARS_BETWEEN_MATCHES,
        ).get_next(datetime)
    except Exception as exc:  # noqa: BLE001 - croniter raises several internal types
        if not is_croniter_no_next_date(exc):
            raise
        raise ValueError(
            f"cron expression never matches a real calendar date: '{raw}'"
        ) from exc


def is_croniter_no_next_date(exc: Exception) -> bool:
    """表达式算不出下一次。常见于年份已经过去的一次性任务，这时视为过期。"""
    return (
        exc.__class__.__name__ == "CroniterBadDateError"
        or "failed to find next date" in str(exc)
    )


def next_cron_datetime(cron_expr: str, base_dt: datetime) -> datetime:
    """Return the next occurrence for a supported 5- or 7-field expression."""
    from croniter import croniter  # type: ignore

    normalized = normalize_cron_expr(cron_expr)
    value = croniter(
        normalized,
        base_dt,
        second_at_beginning=True,
        max_years_between_matches=_MAX_YEARS_BETWEEN_MATCHES,
    ).get_next(datetime)
    if not isinstance(value, datetime):
        raise RuntimeError("croniter returned invalid datetime")
    if value.tzinfo is None:
        return value.replace(tzinfo=base_dt.tzinfo)
    return value


def is_one_shot_cron_expr(expr: str, *, timezone: str = "Asia/Shanghai") -> bool:
    """表达式是否只会触发一次（真一次性）。

    判定与调度器的自然过期语义保持一致：算出第一次触发时刻后，再也算不出第二次
    就视为一次性。字段白名单会漏掉 ``L`` 日、月份缩写这类合法写法，所以直接问
    croniter。非法或永不匹配的表达式返回 False，交给既有校验去报错。
    """
    try:
        normalized = normalize_cron_expr(expr)
        first = next_cron_datetime(
            normalized, _validation_base_datetime(normalized, timezone)
        )
    except Exception:  # noqa: BLE001 - 非法/永不匹配的表达式交给既有校验报错
        return False
    try:
        next_cron_datetime(normalized, first)
    except Exception as exc:  # noqa: BLE001 - croniter raises several internal types
        return is_croniter_no_next_date(exc)
    return False
