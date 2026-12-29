"""Turn-failure events: decide whether to prompt and how to prefill the form.

The platform reports a failed conversation turn through the extension event
``session.turn_failed`` once the error frame has reached the client. Fields
are read defensively from an attribute object or a mapping so either payload
shape works.

Rules taken from the design (「报错反馈」):

- heartbeat / background task errors and errors that open the login dialog
  are not offered for feedback;
- a 「提交反馈」 entry is shown under the reply of the failed turn, or under
  the error line when the turn has no reply, and stays there until the user
  sends a report; once sent the entry reads 「已反馈」, also across restarts;
- the entry opens the problem form the sidebar opens too, with the error,
  code, request id and raw error already written into the description.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from jiuwenswarm.common.i18n import resolved_ui_language

TURN_FAILED_EVENT = "session.turn_failed"

# The web client opens its login dialog for this code; such errors are not
# offered for feedback (design: 会单独弹出登录框的错误不触发).
LOGIN_DIALOG_CODES = frozenset({"login_required"})

SEEN_ERRORS_FILE = "feedback-seen-errors.json"
# Entries of ``feedback-seen-errors.json`` with this prefix were reported;
# entries without it were dismissed by older versions of the plugin.
REPORTED_PREFIX = "reported:"
MAX_SEEN_ERRORS = 200
MAX_FIELD_CHARS = 500
MAX_DESCRIPTION_CHARS = 2000


@dataclass(frozen=True)
class TurnFailure:
    """One failed turn as reported by the platform."""

    session_id: str = ""
    error: str = ""
    code: str = ""
    request_id: str = ""
    raw_error: str = ""
    channel_id: str = ""
    background: bool = False


def _field(value: Any, name: str) -> Any:
    if isinstance(value, Mapping):
        return value.get(name)
    return getattr(value, name, None)


def _text(value: Any) -> str:
    return value.strip()[:MAX_FIELD_CHARS] if isinstance(value, str) else ""


def parse_turn_failure(value: Any, *, session_id: str = "") -> TurnFailure | None:
    """Read a turn-failure payload; None when it carries no error text."""

    if value is None:
        return None
    failure = TurnFailure(
        session_id=_text(_field(value, "session_id")) or session_id.strip(),
        error=_text(_field(value, "error")),
        code=_text(_field(value, "code")),
        request_id=_text(_field(value, "request_id")),
        raw_error=_text(_field(value, "raw_error")),
        channel_id=_text(_field(value, "channel_id")),
        background=_field(value, "background") is True,
    )
    return failure if failure.error else None


def is_ignored(failure: TurnFailure) -> bool:
    """True when the failure must not open the feedback dialog."""

    # The platform already withholds heartbeat runs from this event; the
    # background flag and the login-dialog code are still filtered here so a
    # future publisher cannot turn them into prompts.
    return failure.background or failure.code in LOGIN_DIALOG_CODES


def request_key(request_id: str) -> str:
    """Key of the failure reported for one request."""

    return "req:" + request_id


def failure_key(failure: TurnFailure) -> str:
    """Stable identity of one failure for the once-only prompt."""

    if failure.request_id:
        return request_key(failure.request_id)
    digest = hashlib.sha256(
        "\x00".join((failure.session_id, failure.code, failure.error)).encode("utf-8")
    ).hexdigest()
    return "err:" + digest[:24]


# Labels of the description fields, in the language of the interface. The
# description is the content of a text box, so it is written in one language:
# unlike the other texts it cannot carry both and let the browser choose.
_LABELS = {
    "zh": ("错误信息", "错误码", "请求 ID", "原始错误"),
    "en": ("Error", "Error code", "Request ID", "Raw error"),
}


def prefill_description(failure: TurnFailure, *, language: str | None = None) -> str:
    """Build the problem description written into the form from the failure fields.

    The labels follow the interface language; the error texts themselves are
    left as the platform produced them.
    """

    chinese = (language or resolved_ui_language()) == "zh"
    error_label, code_label, request_label, raw_label = _LABELS["zh" if chinese else "en"]
    # Each language keeps its own convention after the label.
    separator = "：" if chinese else ": "

    def line(label: str, value: str) -> str:
        return label + separator + value

    lines = [line(error_label, failure.error)]
    if failure.code:
        lines.append(line(code_label, failure.code))
    if failure.request_id:
        lines.append(line(request_label, failure.request_id))
    if failure.raw_error and failure.raw_error != failure.error:
        lines.append(line(raw_label, failure.raw_error))
    return "\n".join(lines)[:MAX_DESCRIPTION_CHARS]


class SeenFailures:
    """Persistent record of the failures whose entry the user already answered.

    A reported failure is stored with a prefix, so its entry can be shown as
    「已反馈」 again after a restart; entries of the older format are kept.
    """

    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = threading.Lock()

    def _load(self) -> list[str]:
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        if not isinstance(data, list):
            return []
        return [item for item in data if isinstance(item, str)]

    def is_handled(self, key: str) -> bool:
        """Whether the user already reported this failure."""

        with self._lock:
            seen = self._load()
        return key in seen or REPORTED_PREFIX + key in seen

    def is_reported(self, key: str) -> bool:
        """Whether the user reported this failure, as opposed to ignoring it."""

        with self._lock:
            return REPORTED_PREFIX + key in self._load()

    def mark_reported(self, key: str) -> None:
        """Record that the user sent the report of this failure."""

        with self._lock:
            seen = self._load()
            reported = REPORTED_PREFIX + key
            seen = [item for item in seen if item != key and item != reported] + [reported]
            try:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                tmp = self._path.with_name(self._path.name + ".tmp")
                tmp.write_text(json.dumps(seen[-MAX_SEEN_ERRORS:]), encoding="utf-8")
                os.replace(tmp, self._path)
            except OSError:
                # An unwritable workspace only loses the once-only guarantee.
                pass
