# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Shared list query helpers for connector and plugin catalogues.

Cards may carry both snake_case (new contract) and camelCase (legacy plugin
cards) keys. Accessors below accept either shape so one filtering and paging
implementation serves both catalogues.
"""

from __future__ import annotations

import locale
import math
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Iterable, Mapping, Sequence


# Chinese display names should sort by pinyin, not Unicode codepoint. The OS
# collation gives that where a zh locale is available; fall back to the user
# default and finally to the plain Unicode key.
def _configure_name_collation() -> None:
    for name in ("zh_CN.UTF-8", "Chinese_China.936", ""):
        try:
            locale.setlocale(locale.LC_COLLATE, name)
            return
        except locale.Error:
            continue


_configure_name_collation()

CATEGORY_ID_TO_LABEL: dict[str, str] = {
    "software-development": "Software Development",
    "multimodal-media": "Multimodal & Media",
    "office-productivity": "Office & Productivity",
    "lifestyle-health": "Lifestyle & Health",
    "data-science-research": "Data Science & Research",
    "finance-wealth": "Finance & Wealth",
    "compliance-legal": "Compliance & Legal",
    "content-creation": "Content Creation",
}

_SOURCE_ALIASES = {
    "built_in": "builtin",
    "customize": "local",
    "preset": "enterprise",
    "enterprise_preset": "enterprise",
}


def normalize_source(raw: Any) -> str:
    """Normalize one source value to the public enum."""
    value = str(raw or "").strip().lower()
    return _SOURCE_ALIASES.get(value, value)


def normalize_sources(raw: Any) -> tuple[str, ...]:
    """Normalize a source filter given as list or comma-separated string."""
    if raw is None:
        return ()
    if isinstance(raw, str):
        parts = raw.split(",")
    elif isinstance(raw, (list, tuple, set)):
        parts = [str(part) for part in raw]
    else:
        parts = [str(raw)]
    result: list[str] = []
    for part in parts:
        source = normalize_source(part)
        if source and source not in result:
            result.append(source)
    return tuple(result)


_OTHER_CATEGORY = "__other__"


def resolve_category(raw: Any) -> str:
    """Map a category id to its display label; other values pass through."""
    value = str(raw or "").strip()
    if not value or value.lower() == "all":
        return ""
    if value.lower() == "other":
        return _OTHER_CATEGORY
    return CATEGORY_ID_TO_LABEL.get(value.lower(), value)


def normalize_timestamp(value: Any) -> int:
    """Normalize a stored timestamp to Unix milliseconds."""
    if isinstance(value, bool) or value is None:
        return 0
    if isinstance(value, (int, float)):
        return _normalize_time_value(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return 0
        # Numeric strings follow the numeric magnitude rules; ISO strings do not.
        try:
            return _normalize_time_value(int(text))
        except ValueError:
            try:
                return _normalize_time_value(float(text))
            except ValueError:
                pass
        try:
            return int(datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp() * 1000)
        except ValueError:
            return 0
    return 0


def _normalize_time_value(value: int | float) -> int:
    """Normalize seconds, milliseconds or nanoseconds to Unix milliseconds."""
    # json.load accepts NaN/Infinity; int() would raise and fail the whole catalogue.
    if isinstance(value, float) and not math.isfinite(value):
        return 0
    number = int(value)
    if number <= 0:
        return 0
    if number < 10**12:
        return number * 1000
    if number > 10**15:
        return number // 1_000_000
    return number


def _first(card: Mapping[str, Any], *keys: str) -> Any:
    for key in keys:
        value = card.get(key)
        if value not in (None, ""):
            return value
    return None


def _text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, Mapping):
        return " ".join(str(part) for part in value.values() if isinstance(part, str))
    if isinstance(value, (list, tuple, set)):
        return " ".join(_text(part) for part in value)
    return "" if value is None else str(value)


def package_name(card: Mapping[str, Any]) -> str:
    """Runtime package name used as the stable tie-break key."""
    value = _first(card, "package_name", "packageName", "name", "id")
    return str(value or "")


def display_name(card: Mapping[str, Any]) -> str:
    """Display name with Chinese first, then English, then package name."""
    for key in ("display_name", "displayName"):
        value = card.get(key)
        if isinstance(value, Mapping):
            name = str(value.get("zh") or value.get("en") or "")
            if name:
                return name
        elif isinstance(value, str) and value.strip():
            return value.strip()
    return package_name(card)


def card_description(card: Mapping[str, Any]) -> str:
    for key in ("description", "displayDescription"):
        value = card.get(key)
        if isinstance(value, Mapping):
            text = str(value.get("zh") or value.get("en") or "")
            if text:
                return text
        elif isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def card_category(card: Mapping[str, Any]) -> str:
    return str(card.get("category") or "").strip()


def card_update_time(card: Mapping[str, Any]) -> int:
    value = _first(card, "update_time", "updated_at_ms")
    if value is None:
        value = card.get("updated_at_ns")
    return normalize_timestamp(value)


def card_search_text(card: Mapping[str, Any]) -> str:
    """Join every user-visible searchable field into one lowercase string."""
    values: list[str] = [
        package_name(card),
        display_name(card),
        card_description(card),
        card_category(card),
    ]
    for key in ("display_name", "displayName", "description", "displayDescription"):
        value = card.get(key)
        if isinstance(value, Mapping):
            values.extend(str(part) for part in value.values() if isinstance(part, str))
    for key in ("tags", "tags_i18n"):
        value = card.get(key)
        if isinstance(value, (list, tuple, set)):
            for item in value:
                if isinstance(item, Mapping):
                    values.extend(str(part) for part in item.values() if isinstance(part, str))
                else:
                    values.append(str(item))
    return " ".join(part for part in values if part).casefold()


def matches_query(card: Mapping[str, Any], query: str) -> bool:
    terms = str(query or "").strip().casefold().split()
    if not terms:
        return True
    text = card_search_text(card)
    return all(term in text for term in terms)


def card_metric(card: Mapping[str, Any], field: str) -> float:
    """Read a numeric marketplace metric, treating missing or invalid values as 0."""
    value = card.get(field)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    return float(value)


_VALID_SOURCES = frozenset({"builtin", "hub", "local", "enterprise"})
_VALID_SORT_FIELDS = frozenset(
    {"name", "update_time", "hot_score", "install_count"}
)
_VALID_ORDERS = frozenset({"asc", "desc"})


def validate_list_params(params: Mapping[str, Any] | None) -> None:
    """Reject list filters the catalogue cannot honour instead of ignoring them."""
    params = params or {}
    sources = normalize_sources(params.get("source"))
    invalid_sources = [source for source in sources if source not in _VALID_SOURCES]
    if invalid_sources:
        raise ValueError(f"unsupported source: {invalid_sources[0]}")
    sort_by = str(params.get("sort_by") or "").strip().lower()
    if sort_by and sort_by not in _VALID_SORT_FIELDS:
        raise ValueError(
            "sort_by must be name, update_time, hot_score or install_count"
        )
    order = str(params.get("order") or "").strip().lower()
    if order and order not in _VALID_ORDERS:
        raise ValueError("order must be asc or desc")
    if "installed" in params and params.get("installed") is not None:
        if not isinstance(params.get("installed"), bool):
            raise ValueError("installed must be a boolean")


def filter_cards(
    cards: Iterable[Mapping[str, Any]],
    *,
    sources: Sequence[str] = (),
    category: str = "",
    query: str = "",
    installed: bool | None = None,
) -> list[Mapping[str, Any]]:
    """Apply source, category, installed-state and keyword filters in one pass."""
    source_set = {normalize_source(source) for source in sources}
    wanted_category = resolve_category(category)
    result: list[Mapping[str, Any]] = []
    for card in cards:
        if source_set and normalize_source(card.get("source")) not in source_set:
            continue
        if installed is not None and bool(card.get("installed")) != installed:
            continue
        if wanted_category == _OTHER_CATEGORY:
            if card_category(card):
                continue
        elif wanted_category and card_category(card) != wanted_category:
            continue
        if not matches_query(card, query):
            continue
        result.append(card)
    return result


def sort_cards(
    cards: Iterable[Mapping[str, Any]],
    sort_by: str = "",
    order: str = "desc",
) -> list[Mapping[str, Any]]:
    """Sort cards on the merged result set with a stable package-name tie-break."""
    items = list(cards)
    key = str(sort_by or "").strip().lower()
    if key not in _VALID_SORT_FIELDS:
        return items
    items.sort(key=package_name)
    reverse = str(order or "desc").strip().lower() != "asc"
    if key == "name":
        items.sort(key=lambda card: locale.strxfrm(display_name(card).casefold()), reverse=reverse)
    elif key in {"hot_score", "install_count"}:
        items.sort(key=lambda card: card_metric(card, key), reverse=reverse)
    else:
        items.sort(key=card_update_time, reverse=reverse)
    return items


@dataclass(frozen=True, slots=True)
class PageResult:
    items: list[Mapping[str, Any]]
    total: int
    page: int | None
    page_size: int
    has_more: bool


def parse_page_size(raw: Any, default: int = 20) -> int:
    try:
        size = int(raw)
    except (TypeError, ValueError):
        return default
    if size < 1:
        return default
    return min(size, 100)


def paginate(
    cards: Sequence[Mapping[str, Any]],
    page: Any = None,
    page_size: Any = None,
) -> PageResult:
    """Paginate a merged set; an absent page keeps the legacy full-list shape."""
    size = parse_page_size(page_size)
    if page in (None, ""):
        return PageResult(items=list(cards), total=len(cards), page=None, page_size=size, has_more=False)
    try:
        number = int(page)
    except (TypeError, ValueError):
        number = 1
    if number < 1:
        number = 1
    start = (number - 1) * size
    end = start + size
    return PageResult(
        items=list(cards[start:end]),
        total=len(cards),
        page=number,
        page_size=size,
        has_more=end < len(cards),
    )


def build_category_facets(cards: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Count cards per category label; an empty label is the "other" bucket."""
    counts: dict[str, int] = {}
    for card in cards:
        label = card_category(card)
        counts[label] = counts.get(label, 0) + 1
    return [
        {"category": label, "count": count}
        for label, count in sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    ]


class CatalogResult(list):
    """List-compatible catalogue result carrying list metadata."""

    def __init__(
        self,
        cards: Iterable[Mapping[str, Any]],
        *,
        total: int | None = None,
        degraded: bool = False,
        truncated: bool = False,
        cache: Any = None,
    ):
        super().__init__(cards)
        self.total = len(self) if total is None else total
        self.degraded = degraded
        self.truncated = truncated
        self.cache = cache
