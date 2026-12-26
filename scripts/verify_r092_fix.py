"""R-092 修复验证：执行中切走再切回，busy 渲染必须恢复（计时器/停止按钮/输入态），
且任务正常收敛。捕获前端 console 的 processing_status 决策日志用于归因。

用法：uv run python scripts/verify_r092_fix.py
"""
import logging

logging.basicConfig(level=logging.INFO, format="%(message)s")
logger = logging.getLogger(__name__)

import asyncio
import json
import sys
import os

sys.path[:0] = [os.path.dirname(os.path.abspath(__file__))]

from playwright.async_api import async_playwright

FRONTEND = "http://localhost:6173"

STATE_PROBE = """() => ({
    elapsedVariant: document.querySelector('[data-testid="chat-panel-turn-elapsed"]')?.getAttribute('data-variant'),
    elapsedValue: document.querySelector('[data-testid="chat-panel-turn-elapsed-value"]')?.textContent,
    sendVariant: document.querySelector('[data-testid="chat-panel-input-send"]')?.getAttribute('data-variant'),
    composerEditable: document.querySelector('[data-testid="chat-panel-input"]')?.getAttribute('contenteditable'),
})"""


async def main():
    console_logs = []
    pageerrors = []
    async with async_playwright() as p:
        browser = await p.chromium.launch(channel="chromium", headless=True)
        page = await browser.new_page()

        def _collect_console(m):
            if m.type in ("info", "warning", "error"):
                console_logs.append(f"{m.type}: {m.text}")

        page.on("console", _collect_console)
        page.on("pageerror", lambda e: pageerrors.append(str(e)[:200]))

        await page.goto(FRONTEND, wait_until="networkidle", timeout=45000)
        await page.wait_for_timeout(2500)

        # 新建会话并发送长任务（数到 40，运行足够久）
        await page.locator('[data-testid="multi-session-new-conversation-button"]').first.click()
        await page.wait_for_timeout(1500)
        composer = page.locator('[data-testid="chat-panel-input"]').first
        await composer.click()
        await page.keyboard.type("写一篇2000字的深度文章，介绍春秋战国时期的百家争鸣，要求分六个部分，每部分不少于300字。", delay=10)
        await page.keyboard.press("Enter")
        await page.wait_for_timeout(3000)

        busy_before = await page.evaluate(STATE_PROBE)
        logger.info(f"[R092] 切走前 busy: {json.dumps(busy_before, ensure_ascii=False)}")
        if busy_before.get("sendVariant") != "stop":
            logger.info("[R092] WARN: 切走前未进入 busy（sendVariant != stop），场景不成立")
        first_sid = await page.evaluate("() => window.location.pathname.match(/\\/chat\\/([^/]+)/)?.[1] || ''")
        logger.info(f"[R092] 原会话 id: {first_sid}")
        if not first_sid:
            logger.info("[R092] WARN: 未能取得原会话路由 id")

        # 切走：新建第二个会话并发一条短任务（双 busy 变体）
        await page.locator('[data-testid="multi-session-new-conversation-button"]').first.click()
        await page.wait_for_timeout(2000)
        composer2 = page.locator('[data-testid="chat-panel-input"]').first
        await composer2.click()
        await page.keyboard.type("用一句话回答：9+9等于几？另外详细解释一下九九乘法表的历史渊源，不少于500字。", delay=10)
        await page.keyboard.press("Enter")
        await page.wait_for_timeout(2500)

        # SPA 路由切回原会话（等价于点会话列表项；本环境无默认项目，侧栏列表为空）
        switched = False
        if first_sid:
            switched = await page.evaluate("""(sid) => {
                const target = '/chat/' + encodeURIComponent(sid);
                if (window.location.pathname === target) return false;
                window.history.pushState(null, '', target);
                window.dispatchEvent(new PopStateEvent('popstate'));
                return true;
            }""", first_sid)
            await page.wait_for_timeout(3500)
        logger.info(f"[R092] SPA 切回已执行: {switched}, 当前路径: {await page.evaluate('() => window.location.pathname')}")

        state_after = await page.evaluate(STATE_PROBE)
        logger.info(f"[R092] 切回后状态: {json.dumps(state_after, ensure_ascii=False)}")

        busy_restored = (
            state_after.get("sendVariant") == "stop"
            and state_after.get("elapsedVariant") in ("active", "starting")
        )
        logger.info(f"[R092] 切回后 busy 恢复: {busy_restored}")

        # ── 重连路径：任务仍运行时整页刷新（runtime 全量重建）──
        still_busy = await page.evaluate(
            "() => document.querySelector('[data-testid=\"chat-panel-input-send\"]')"
            "?.getAttribute('data-variant')"
        )
        if still_busy == "stop":
            await page.reload(wait_until="networkidle", timeout=45000)
            reload_restored = False
            reload_state = None
            # 刷新后 12s 内 busy 必须恢复（runtime 从 metadata/快照/状态帧重建）
            for _ in range(8):
                await page.wait_for_timeout(1500)
                reload_state = await page.evaluate(STATE_PROBE)
                if (reload_state.get("sendVariant") == "stop"
                        and reload_state.get("elapsedVariant") in ("active", "starting")):
                    reload_restored = True
                    break
            logger.info(f"[R092] 刷新后(任务仍运行)状态: {json.dumps(reload_state, ensure_ascii=False)}")
            logger.info(f"[R092] 刷新后 busy 恢复: {reload_restored}")
        else:
            reload_restored = None
            logger.info("[R092] 刷新场景跳过：切回后任务已结束")


        # 等任务自然收敛（2000 字文章生成可达数分钟）
        settled = False
        final_state = None
        for _ in range(150):
            await page.wait_for_timeout(2000)
            st = await page.evaluate(STATE_PROBE)
            final_state = st
            if st.get("sendVariant") == "send" and st.get("elapsedVariant") in (None, "finished"):
                settled = True
                break
        logger.info(f"[R092] 任务收敛: {settled}，终态: {json.dumps(final_state, ensure_ascii=False)}")
        ok = busy_restored and settled and (reload_restored is not False)
        logger.info(f"[R092] VERDICT: {'PASS' if ok else 'FAIL'}")

        ps_logs = [entry for entry in console_logs if "processing_status" in entry]
        logger.info(f"\n[R092] processing_status 决策日志 ({len(ps_logs)} 条，尾部 20):")
        for line in ps_logs[-20:]:
            logger.info("  ", line[:300])
        meta_logs = [entry for entry in console_logs if "metadata.settled" in entry]
        logger.info(f"\n[R092] metadata.settled 日志 ({len(meta_logs)} 条，尾部 4):")
        for line in meta_logs[-4:]:
            logger.info("  ", line[:300])
        if pageerrors:
            logger.info(f"\n[R092] pageerror: {pageerrors[:3]}")

        await browser.close()


asyncio.run(main())
