# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Browser PKCE with a dedicated test account, a short-lived JWT and an HTTP chat gateway."""

import asyncio
import base64
import hashlib
import json
import os
import time
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

import pytest


EDITOR = ".chat-input-editor[contenteditable=true]"
HANDOFF = "JSON.parse(localStorage.getItem('openjiuwen_federation')).access_token"
EXPIRY = "Number(JSON.parse(localStorage.getItem('openjiuwen_federated_session') || '{}').expiresAt)"


def token_info(bearer: str) -> dict:
    raw = bearer.removeprefix("Bearer ")
    payload = raw.split(".")[1]
    claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    return {
        "fingerprint": hashlib.sha256(raw.encode()).hexdigest()[:12],
        "subject": hashlib.sha256(claims["sub"].encode()).hexdigest()[:12],
        "iat": claims["iat"],
        "exp": claims["exp"],
    }


def is_chat(request) -> bool:
    return request.method == "POST" and urlsplit(request.url).path.endswith("/chat/completions")


class Traffic:
    def __init__(self):
        self.chats = {}
        self.handoffs = []
        self.blocked = []
        self.sessions = {}
        self.marker = f"QA-tabs-{uuid4().hex[:10]}"

    def observe(self, page, tab: str) -> None:
        page.on("request", lambda req: self.record_request(req, tab))
        page.on("response", lambda res: self.record_response(res, tab))

    def record_request(self, request, tab: str) -> None:
        if not is_chat(request):
            return
        headers = request.headers
        bearer = headers.get("x-user-token")
        sent = request.timing["startTime"] / 1000
        params = request.post_data_json
        self.chats[request] = {
            "tab": tab, "sent": sent if sent > 0 else time.time(), "mode": params.get("mode"),
            "token": token_info(bearer) if bearer else None,
        }
        sid = params.get("session_id") or headers.get("x-session-id")
        if sid and sid.startswith("web_") and self.marker in params.get("query", ""):
            self.sessions[sid] = {k: v for k, v in headers.items() if k.startswith("x-") and k != "x-user-token"}

    def record_response(self, response, tab: str) -> None:
        request = response.request
        if request in self.chats:
            self.chats[request]["status"] = response.status
        if request.method == "POST" and urlsplit(response.url).path.endswith("/token-handoff"):
            self.handoffs.append({"tab": tab, "status": response.status, "token": token_info(request.headers["x-user-token"])})

    async def block_silent(self, route) -> None:
        self.blocked.append(time.time())
        await route.abort("connectionrefused")


async def sign_in(page, base: str) -> None:
    connection = os.environ["FEDERATION_TEST_CONNECTION"]
    await page.goto(base + "/auth")
    await page.get_by_test_id("auth-login-language-zh").click()
    await page.locator(f'[data-testid=user-login-federation-btn][data-variant="{connection}"]').click()
    await page.locator("#username").fill(os.environ["FEDERATION_TEST_USER"])
    await page.locator("#password").fill(os.environ["FEDERATION_TEST_PASSWORD"])
    await page.locator("#kc-login").click()
    await page.locator(EDITOR).first.wait_for(timeout=40000)


async def chat(page, traffic: Traffic, mode: str) -> dict:
    trigger = page.get_by_test_id("chat-panel-mode-select-trigger")
    if await trigger.get_attribute("data-variant") != mode:
        await trigger.click()
        await page.locator(f'[data-testid=chat-panel-mode-select-option][data-variant="{mode}"]').click()
    await page.locator(EDITOR).first.fill(f"{traffic.marker} {mode}。请只用数字回答，三十五加二十七等于多少？")
    async with page.expect_response(lambda r: is_chat(r.request) and r.status == 200, timeout=35000) as sent:
        await page.get_by_test_id("chat-panel-input-send").click()
    outgoing = traffic.chats[(await sent.value).request]
    assert outgoing["mode"].split(".")[0] == mode
    return outgoing


async def renewed_token(page, traffic: Traffic, tab: str, previous: dict) -> dict:
    await page.wait_for_function(f"previous => {EXPIRY} > previous", arg=previous["exp"] * 1000, timeout=150000)
    current = token_info(await page.evaluate(HANDOFF))
    assert current["fingerprint"] != previous["fingerprint"] and current["subject"] == previous["subject"]
    assert {"tab": tab, "status": 200, "token": current} in traffic.handoffs
    return current


async def check_success(b, traffic: Traffic, old: dict) -> None:
    renewed = await renewed_token(b, traffic, "B", old)
    await asyncio.sleep(max(0, old["exp"] + 1 - time.time()))
    outgoing = await chat(b, traffic, "team")
    assert outgoing["token"] == renewed and old["exp"] < outgoing["sent"] < renewed["exp"]


async def check_expiry(b, traffic: Traffic, old: dict) -> None:
    await b.context.route("**/protocol/openid-connect/auth?*prompt=none*", traffic.block_silent)
    await b.context.route("**/protocol/openid-connect/token", traffic.block_silent)
    assert (await chat(b, traffic, "team"))["token"] == old
    notice = b.get_by_test_id("auth-expired-notice")
    await notice.wait_for(timeout=150000)
    assert urlsplit(b.url).path.rstrip("/").endswith("/auth") and not await b.locator(EDITOR).count()
    chinese = await b.get_by_test_id("auth-login-language-zh").get_attribute("aria-pressed") == "true"
    expected = "登录授权已过期，请重新登录" if chinese else "Your login authorization has expired. Please sign in again."
    assert await notice.inner_text() == expected
    assert traffic.blocked and time.time() >= old["exp"]
    assert not any(h["tab"] == "B" and h["status"] == 200 for h in traffic.handoffs)


async def clean_chats(browser, base: str, traffic: Traffic, insecure: bool) -> None:
    if not traffic.sessions:
        return
    # The failure path revokes the original platform session. Delete only chats created by this run.
    context = await browser.new_context(ignore_https_errors=insecure)
    try:
        page = await context.new_page()
        await sign_in(page, base)
        for sid, scope in traffic.sessions.items():
            status = await page.evaluate("""async ([id, headers]) => {
              headers.Authorization = 'Bearer ' + localStorage.getItem('openjiuwen_access_token');
              return (await fetch('/gateway-api/v1/sessions/' + encodeURIComponent(id),
                {method: 'DELETE', headers})).status;
            }""", [sid, scope])
            assert status in (200, 204, 404)
    finally:
        await context.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("allow_renewal", [True, False], ids=["renew", "expire"])
async def test_independent_tab_chat_after_login_tab_closes(allow_renewal: bool):
    base = os.getenv("FEDERATION_TEST_URL")
    if not base:
        pytest.skip("Set FEDERATION_TEST_URL and supply a dedicated PKCE login to run")
    playwright = pytest.importorskip("playwright.async_api")
    insecure = os.getenv("FEDERATION_TEST_SELF_SIGNED") == "1"
    traffic = Traffic()
    async with playwright.async_playwright() as driver:
        browser = await driver.chromium.launch(channel=os.getenv("FEDERATION_TEST_BROWSER") or None)
        context = await browser.new_context(locale="zh-CN", ignore_https_errors=insecure)
        try:
            a = await context.new_page()
            traffic.observe(a, "A")
            await sign_in(a, base)
            original = token_info(await a.evaluate(HANDOFF))
            accepted = await renewed_token(a, traffic, "A", original)
            assert (await chat(a, traffic, "agent"))["token"] == accepted
            b = await context.new_page()
            traffic.observe(b, "B")
            await b.goto(base + "/chat/new", wait_until="domcontentloaded")
            assert await b.evaluate("!window.opener && !Object.keys(sessionStorage).some(k => k.startsWith('oidc.user:'))")
            await a.close()
            assert context.pages == [b]
            await b.locator(EDITOR).first.wait_for(timeout=35000)
            await (check_success(b, traffic, accepted) if allow_renewal else check_expiry(b, traffic, accepted))
            rows = list(traffic.chats.values())
            assert all(row["token"] and row["sent"] < row["token"]["exp"] for row in rows)
            assert {row["tab"] for row in rows} == {"A", "B"}
            assert len(traffic.sessions) == 2
            output = os.getenv("FEDERATION_TEST_ARTIFACTS")
            if output:
                folder = Path(output)
                folder.mkdir(parents=True, exist_ok=True)
                case = "renew" if allow_renewal else "expire"
                await b.screenshot(path=folder / ("renew-cluster-chat.png" if allow_renewal else "expire-login.png"))
                report = {"initial": original, "handoffs": traffic.handoffs, "chat": rows, "blocked_renewals": traffic.blocked,
                          "completed": time.time(), "independent_B": True, "other_pages": len(context.pages) - 1}
                (folder / f"{case}.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
            if not allow_renewal:
                await b.goto(base + "/chat/new")
                await b.get_by_test_id("user-login-submit-btn").wait_for()
                assert not await b.locator(EDITOR).count() and len(traffic.chats) == len(rows)
        finally:
            try:
                await clean_chats(browser, base, traffic, insecure)
            finally:
                await browser.close()
