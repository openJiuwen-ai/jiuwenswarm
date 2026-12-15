# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""A proxied signed download keeps the caller's credentials (#7964)."""

from __future__ import annotations

from jiuwenswarm.channels.web.download_headers import download_forward_headers


def test_relays_the_caller_session_and_range() -> None:
    forwarded = download_forward_headers({
        "Cookie": "sid=abc",
        "Authorization": "Bearer token",
        "X-Jiuwen-Web-Surface": "desktop",
        "Range": "bytes=0-99",
    })

    assert forwarded == {
        "Cookie": "sid=abc",
        "Authorization": "Bearer token",
        "X-Jiuwen-Web-Surface": "desktop",
        "Range": "bytes=0-99",
    }


def test_header_lookup_is_case_insensitive() -> None:
    """``self.headers`` is an email.Message; a plain mapping must behave the same."""
    forwarded = download_forward_headers({
        "cookie": "sid=abc",
        "x-jiuwen-web-surface": "desktop",
    })

    assert forwarded == {"Cookie": "sid=abc", "X-Jiuwen-Web-Surface": "desktop"}


def test_never_relays_host_or_unrelated_headers() -> None:
    forwarded = download_forward_headers({
        "Host": "localhost:19000",
        "Accept": "image/png",
        "User-Agent": "browser",
    })

    assert forwarded == {}


def test_empty_credentials_are_not_forwarded() -> None:
    assert download_forward_headers({"Cookie": "", "Authorization": None}) == {}