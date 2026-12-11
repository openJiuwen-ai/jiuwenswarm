"""第二阶段 UI 深度采集（Playwright）：R-023 aria/R-092 切回状态/R-155 停止标记/
执行中 archive 的 UI 表面。只采集与判定，不做修复。
"""
import asyncio
import json
import os
import sys
import uuid

sys.path[:0] = [os.path.dirname(os.path.abspath(__file__))]

from recheck_issues import Client, WS_URL, note, collect_state  # noqa: E402


async def make_session(client, title):
    create = await client.ok_request("session.create", {
        "create_token": str(uuid.uuid4()), "mode": "agent", "is_swarm": False,
        "title": title, "persist_session": True,
    }, timeout=60)
    return create.get("session_id") or create.get("id")


async def main():
    pageerrors = []
    findings = {}
    from playwright.async_api import async_playwright
    async with async_playwright() as p:
        browser = await p.chromium.launch(channel="chromium", headless=True)
        page = await browser.new_page()
        page.on("pageerror", lambda e: pageerrors.append(str(e)[:150]))
        await page.goto("http://localhost:6173", wait_until="networkidle", timeout=45000)
        await page.wait_for_timeout(2500)
        await page.locator('[data-testid="multi-session-new-conversation-button"]').first.click()
        await page.wait_for_timeout(2000)
        composer = page.locator('[data-testid="chat-panel-input"]').first
        await composer.click()
        await page.keyboard.type("数到40，一个一个数，不要省略。", delay=20)
        await page.keyboard.press("Enter")
        await page.wait_for_timeout(3500)

        # ── R-023 相邻观察：轮中停止控件的 aria 与 icon-only 形态 ──
        r023 = await page.evaluate("""() => {
            const btns = [...document.querySelectorAll('button')].filter(b =>
                (b.textContent || '').includes('停止') ||
                (b.querySelector('svg') && !b.textContent.trim()));
            return btns.slice(0, 6).map(b => ({
                text: (b.textContent || '').trim().slice(0, 20),
                ariaLabel: b.getAttribute('aria-label'),
                title: b.getAttribute('title'),
                hasSvg: !!b.querySelector('svg'),
                testid: b.getAttribute('data-testid'),
            }));
        }""")
        findings["R-023_stop_button_attributes"] = r023
        note(f"[R-023 观察] 轮中按钮形态: {json.dumps(r023, ensure_ascii=False)[:300]}")

        # ── R-092：执行中新建会话再切回，停止按钮/输入框状态 ──
        # 注意：切回必须定向到"正在执行的那个会话"。旧版实现点击列表第一项，
        # 在多会话环境下点到无关旧会话，探针读到错误会话的 UI → 误判丢状态。
        first_sid = await page.evaluate(
            "() => window.location.pathname.match(/\\/chat\\/([^/]+)/)?.[1] || ''")
        await page.locator('[data-testid="multi-session-new-conversation-button"]').first.click()
        await page.wait_for_timeout(2000)
        composer2 = page.locator('[data-testid="chat-panel-input"]').first
        await composer2.click()
        await page.keyboard.type("用一句话回答：9+9等于几？", delay=15)
        await page.keyboard.press("Enter")
        await page.wait_for_timeout(1200)
        # 定向切回原会话（SPA 路由，等价于点会话列表项）
        if first_sid:
            await page.evaluate("""(sid) => {
                window.history.pushState(null, '', '/chat/' + encodeURIComponent(sid));
                window.dispatchEvent(new PopStateEvent('popstate'));
            }""", first_sid)
            await page.wait_for_timeout(2500)
        r092 = await page.evaluate("""() => ({
            elapsedVariant: document
                .querySelector('[data-testid="chat-panel-turn-elapsed"]')
                ?.getAttribute('data-variant'),
            elapsed: document.querySelector('[data-testid="chat-panel-turn-elapsed-value"]')?.textContent,
            sendVariant: document.querySelector('[data-testid="chat-panel-input-send"]')?.getAttribute('data-variant'),
            routeSession: window.location.pathname.match(/\\/chat\\/([^/]+)/)?.[1] ?? null,
        })""")
        findings["R-092_switch_back_state"] = r092
        note(f"[R-092] 切回原会话状态: {json.dumps(r092, ensure_ascii=False)[:300]}")

        # ── R-155：停止后的回复 stopped 标记 ──
        # 当前已切回执行中的轮；发送停止
        stop_result = await page.evaluate("""() => {
            const btn = [...document.querySelectorAll('button')].find(b => (b.textContent || '').includes('停止'));
            if (btn) { btn.click(); return 'clicked'; }
            return 'no-stop-button';
        }""")
        await page.wait_for_timeout(4000)
        r155_live = await page.evaluate("""() => ({
            elapsedVariant: document
                .querySelector('[data-testid="chat-panel-turn-elapsed"]')
                ?.getAttribute('data-variant'),
            elapsed: document.querySelector('[data-testid="chat-panel-turn-elapsed-value"]')?.textContent,
            hasStoppedMark: document.body.innerText.includes('已停止')
                || document.body.innerText.includes('已中断'),
        })""")
        findings["R-155_stop_mark_live"] = {"stop_result": stop_result, **r155_live}
        note(f"[R-155] 停止后实时: {json.dumps(r155_live, ensure_ascii=False)[:250]}")
        # 刷新后部分回复与 stopped 标记
        await page.reload(wait_until="networkidle", timeout=45000)
        await page.wait_for_timeout(4000)
        r155_after = await page.evaluate("""() => ({
            elapsedVariant: document
                .querySelector('[data-testid="chat-panel-turn-elapsed"]')
                ?.getAttribute('data-variant'),
            hasStoppedMark: document.body.innerText.includes('已停止')
                || document.body.innerText.includes('已中断'),
            badge: !!document.querySelector('.conversation-list-item__status-error'),
            partialReplyLen: (document.body.innerText.match(/\\d+/g) || []).length,
        })""")
        findings["R-155_stop_mark_after_reload"] = r155_after
        note(f"[R-155] 刷新后: {json.dumps(r155_after, ensure_ascii=False)[:250]}")

        # ── 执行中 archive 的 UI 表面（R-141 系列证据会话已验证服务端；此处看 UI） ──
        # 新会话 → 执行中 → WS archive → 观察 UI
        import websockets
        from recheck_issues import WS_URL as WURL
        ws = await websockets.connect(WURL)
        api = Client(ws)
        try:
            sid = await make_session(api, "p2-archive-ui")
            await api.ok_request("chat.send", {
                "session_id": sid, "content": "数到30，一个一个数，不要省略。", "mode": "agent"},
                timeout=60, is_stream=True)
            await page.wait_for_timeout(1000)
            await api.ok_request("session.archive", {"session_id": sid}, timeout=30)
            await page.wait_for_timeout(3000)
            archive_ui = await page.evaluate("""() => ({
                bodyHasArchivedError: document.body.innerText.includes('archived')
                || document.body.innerText.includes('已归档'),
                pageerrorFree: true,
            })""")
            meta = await api.ok_request("session.get_metadata", {"session_id": sid}, timeout=30)
            findings["archive_ui_surface"] = {
                "ui": archive_ui,
                "metadata_error": str((meta.get("error") or meta.get("payload") or meta))[:160],
            }
            note(f"[archive-UI] UI 表面: {json.dumps(archive_ui, ensure_ascii=False)[:200]}")
            try:
                meta2 = await api.ok_request("session.get_metadata", {"session_id": sid}, timeout=15)
                note(f"[archive-UI] 二次 metadata: {json.dumps(meta2, ensure_ascii=False)[:200]}")
                findings["archive_ui_surface"]["second_metadata"] = meta2
            except Exception as exc:
                findings["archive_ui_surface"]["second_metadata"] = f"{type(exc).__name__}: {str(exc)[:120]}"
                note(f"[archive-UI] 二次 metadata: {type(exc).__name__} {str(exc)[:120]}")
        except Exception as exc:
            findings["archive_ui_surface"] = {"error": f"{type(exc).__name__}: {str(exc)[:160]}"}
            note(f"[archive-UI] 采集异常: {exc}")
        finally:
            await ws.close()
        await browser.close()

    findings["pageerrors"] = pageerrors
    out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "recheck-p2-ui-results.json")
    with open(out, "w", encoding="utf-8") as fh:
        json.dump(findings, fh, ensure_ascii=False, indent=2)
    note(f"[P2-UI] results -> {out}")


asyncio.run(main())
