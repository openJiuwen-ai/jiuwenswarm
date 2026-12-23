"""WebUI Gateway 侧最小兼容符号。"""

from __future__ import annotations

import re
from typing import Any

SPLASH_SLOT = "application.splash"
_KEY = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


class BrowserBridge:
    @staticmethod
    def appearance_declaration(ui_package: Any) -> Any:
        del ui_package
        return None

    @staticmethod
    def splash_declaration(ui_package: Any) -> Any:
        del ui_package
        return None


def valid_instance_key(value: Any, *, required: bool = False) -> bool:
    if value is None or value == "":
        return not required
    return isinstance(value, str) and _KEY.fullmatch(value) is not None
