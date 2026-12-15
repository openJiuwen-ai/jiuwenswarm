# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Headers a proxied ``/file-api/download`` request must relay upstream.

The download link carries its own signed token, but the preview is an iframe
navigation of an already authenticated browser session: the AgentServer checks
the caller's session headers as well. Relaying only ``token``/``Range`` dropped
that session and turned a valid preview into ``401 not authenticated`` (#7964).
"""

from __future__ import annotations

from collections.abc import Mapping

#: Caller credentials and range hints, in a fixed order for stable tests.
FORWARDED_DOWNLOAD_HEADERS = ("Cookie", "Authorization", "X-Jiuwen-Web-Surface", "Range")


def download_forward_headers(headers: Mapping[str, str | None]) -> dict[str, str]:
    """Return the caller headers a download proxy must pass upstream.

    ``Host`` is deliberately absent: the proxy sets it from the target, and a
    relaying of the original host would defeat the upstream's own routing.
    """
    wanted = {name.lower(): name for name in FORWARDED_DOWNLOAD_HEADERS}
    forwarded: dict[str, str] = {}
    for key, value in headers.items():
        canonical = wanted.get(str(key).strip().lower())
        if canonical and value:
            forwarded[canonical] = value
    return forwarded
