"""Host-owned Bilibili QR login over the existing PCS Gateway methods."""

from __future__ import annotations

import asyncio
import contextlib
import time
from datetime import UTC, datetime
from urllib.parse import urlsplit

import httpx

_QR_ROOT = "https://passport.bilibili.com/x/passport-login/web/qrcode/"
_NAV_URL = "https://api.bilibili.com/x/web-interface/nav"
_COOKIE_NAMES = {"SESSDATA", "bili_jct", "DedeUserID", "DedeUserID__ckMd5", "sid", "buvid3", "buvid4"}


def result(state, *, url=None, expires=None, account=None, reason=None):
    value = {"provider": "bilibili", "state": state, "verification_url": url,
             "expires_at": datetime.fromtimestamp(expires, UTC).isoformat() if expires else None,
             "error": None, "account": account}
    if reason:
        value["error_reason"] = reason
    return value


def _core_helpers():
    # Lazy import keeps existing Host features usable until the matching Core is installed.
    from openjiuwen.harness.personal_context.fetch.bilibili_api import (
        AUTH_FILENAME, authorized_cookies, state_path, write_state,
    )
    return AUTH_FILENAME, authorized_cookies, state_path, write_state


async def _request(url, *, params=None, cookies=None):
    headers = {"User-Agent": "Mozilla/5.0", "Referer": "https://www.bilibili.com/"}
    if cookies:
        headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in cookies.items())
    async with asyncio.timeout(15):
        async with httpx.AsyncClient(timeout=15, follow_redirects=False) as client:
            async with client.stream("GET", url, params=params, headers=headers) as response:
                if response.status_code in {403, 412, 429}:
                    raise ValueError("verification_required")
                response.raise_for_status()
                data = bytearray()
                async for chunk in response.aiter_bytes():
                    data.extend(chunk)
                    if len(data) > 1024 * 1024:
                        raise ValueError("authorization_failed")
                import json

                payload = json.loads(data)
                if payload.get("code") in {-352, -412, -509}:
                    raise ValueError("verification_required")
                if payload.get("code") != 0 or not isinstance(payload.get("data"), dict):
                    raise ValueError("authorization_failed")
                cookie_values = {cookie.name: cookie.value for cookie in response.cookies.jar
                                 if cookie.name in _COOKIE_NAMES and cookie.domain.lstrip(".") == "bilibili.com"}
                return payload["data"], cookie_values


async def verify_connection(state):
    from openjiuwen.harness.personal_context.fetch.bilibili_api import run_state_io

    _, read_cookies, _, _ = _core_helpers()
    cookies = await run_state_io(read_cookies, state["home"])
    nav, _ = await _request(_NAV_URL, cookies=cookies)
    if not nav.get("isLogin"):
        raise ValueError("authorization_required")
    return str(nav.get("uname") or nav.get("mid") or "")[:128]


async def has_saved_connection(state):
    try:
        from openjiuwen.harness.personal_context.fetch.bilibili_api import run_state_io

        _, read_cookies, _, _ = _core_helpers()
        return bool(await run_state_io(read_cookies, state["home"]))
    except Exception:
        return False


def cancel_authorization(state):
    from jiuwenswarm.server.personal_context.bilibili_transcription import cancel_install

    cancel_install(state)
    state["generation"] += 1
    state["challenge"] = None
    task = state["poll_task"]
    state["poll_task"] = None
    if task is not None and not task.done():
        task.cancel()
        task.add_done_callback(_consume)


def _consume(task):
    with contextlib.suppress(asyncio.CancelledError, Exception):
        task.result()


async def authorize(state, credentials, reauthorize):
    if isinstance(credentials, dict) and "action" in credentials:
        from jiuwenswarm.server.personal_context.bilibili_transcription import command

        await command(state, credentials)
        return await status(state, verify=False)
    if credentials is not None and credentials != {"cancel": True}:
        raise ValueError("credentials_invalid")
    if credentials == {"cancel": True}:
        cancel_authorization(state)
        return await status(state)
    if not reauthorize:
        current = await status(state)
        if current["state"] in {"authorized", "authorizing"}:
            return current
    from jiuwenswarm.server.personal_context.bilibili_transcription import component_status
    # A previously connected account keeps reauthorization and external ASR.
    existing_connection = await has_saved_connection(state)
    if not existing_connection and (await component_status(state))["state"] != "ready":
        return result("not_authorized", reason="transcription_required")
    cancel_authorization(state)
    generation = state["generation"]
    data, _ = await _request(_QR_ROOT + "generate")
    url, token = data.get("url"), data.get("qrcode_key")
    if not isinstance(url, str) or not isinstance(token, str) or len(token) > 512:
        raise ValueError("authorization_failed")
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.hostname not in {"passport.bilibili.com", "account.bilibili.com"}:
        raise ValueError("authorization_failed")
    if any((parsed.username, parsed.password, parsed.port)):
        raise ValueError("authorization_failed")
    if generation != state["generation"]:
        return result("not_authorized")
    expires = time.time() + 180
    state["challenge"] = {"generation": generation, "key": token, "url": url, "expires": expires}
    return result("authorizing", url=url, expires=expires)


async def _poll(state, challenge):
    data, cookies = await _request(_QR_ROOT + "poll", params={"qrcode_key": challenge["key"]})
    if state["challenge"] is not challenge:
        return result("not_authorized")
    code = data.get("code")
    if code in {86101, 86090}:
        return result("authorizing", url=challenge["url"], expires=challenge["expires"])
    if code == 86038:
        state["challenge"] = None
        return result("authorization_failed", reason="expired")
    if code != 0 or not cookies.get("SESSDATA") or not cookies.get("bili_jct"):
        raise ValueError("authorization_failed")
    nav, _ = await _request(_NAV_URL, cookies=cookies)
    if not nav.get("isLogin"):
        raise ValueError("authorization_failed")
    if state["challenge"] is not challenge:
        return result("not_authorized")
    filename, _, path_for, save = _core_helpers()
    from openjiuwen.harness.personal_context.fetch.bilibili_api import run_state_io

    def save_connection():
        if state["challenge"] is not challenge:
            raise ValueError("authorization_cancelled")
        save(path_for(state["home"], filename), {"cookies": cookies, "account": str(nav.get("uname") or "")[:128]})
        # An atomic replace already entered in the OS may finish after the
        # caller is cancelled. Invalidate verifications of the previous file.
        state["write_revision"] = state.get("write_revision", 0) + 1
        state["verified"] = None

    await run_state_io(save_connection, auth_write=True)
    if state["challenge"] is not challenge:
        return result("not_authorized")
    state["challenge"] = None
    state["verified"] = (time.monotonic(), str(nav.get("uname") or "")[:128])
    return result("authorized", account=state["verified"][1])


async def status(state, *, verify=True):
    challenge = state["challenge"]
    if challenge is not None:
        if time.time() >= challenge["expires"]:
            cancel_authorization(state)
            return result("authorization_failed", reason="expired")
        if not verify:
            return result("authorizing", url=challenge["url"], expires=challenge["expires"])
        if state["poll_task"] is None or state["poll_task"].done():
            state["poll_task"] = asyncio.create_task(_poll(state, challenge))
            state["poll_task"].add_done_callback(_consume)
        try:
            return await asyncio.shield(state["poll_task"])
        except asyncio.CancelledError:
            current = asyncio.current_task()
            if current is not None and current.cancelling():
                raise
            if challenge is not state["challenge"]:
                return result("not_authorized")
            raise
        except (OSError, ValueError, httpx.HTTPError) as exc:
            reason = "verification_required" if str(exc) == "verification_required" else "authorization_failed"
            if reason == "verification_required":
                cancel_authorization(state)
            return result("authorization_failed", reason=reason)
    cached = state["verified"]
    if cached and (not verify or time.monotonic() - cached[0] < 60):
        return result("authorized", account=cached[1])
    if not verify:
        return result("not_authorized")
    generation = state["generation"]
    write_revision = state.get("write_revision", 0)
    try:
        account = await verify_connection(state)
    except ValueError as exc:
        if str(exc) == "verification_required":
            return result("authorization_failed", reason="verification_required")
        return result("not_authorized")
    except Exception:
        return result("not_authorized")
    if (generation != state["generation"]
            or write_revision != state.get("write_revision", 0)):
        return result("not_authorized")
    state["verified"] = (time.monotonic(), account)
    return result("authorized", account=account)
