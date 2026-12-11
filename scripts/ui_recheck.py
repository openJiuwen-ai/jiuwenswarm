import logging

logging.basicConfig(level=logging.INFO, format="%(message)s")
logger = logging.getLogger(__name__)

import asyncio
import glob
import os
import re
import subprocess
from playwright.async_api import async_playwright

BADGE = '.conversation-list-item__status-error'


async def main():
    pageerrors = []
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
        # 长轮次：确保 kill 稳定落在轮中（数到 30 约 4s 就完成，kill 易错过窗口）
        await page.keyboard.type("数到60，一个一个数，不要省略。", delay=20)
        await page.keyboard.press("Enter")
        await page.wait_for_timeout(3500)
        state1 = await page.evaluate("""() => ({
            elapsed: document.querySelector('[data-testid="chat-panel-turn-elapsed-value"]')?.textContent,
            elapsedVariant: document
                .querySelector('[data-testid="chat-panel-turn-elapsed"]')
                ?.getAttribute('data-variant'),
            badgeLive: !!document.querySelector('.conversation-list-item__status-error'),
        })""")
        logger.info("轮中:", state1, flush=True)
        log_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        logs = sorted(glob.glob(os.path.join(log_dir, "logs", "swarm-*.log")))
        pid = None
        with open(logs[-1], encoding="utf-8", errors="replace") as fh:
            for line in fh:
                m = re.search(r"agent_ready pid=(\d+)", line)
                if m:
                    pid = int(m.group(1))
        logger.info("killing worker pid:", pid, flush=True)
        if pid:
            subprocess.run(["C:/Windows/System32/taskkill.exe", "/F", "/PID", str(pid)], capture_output=True)
        # 等错误显示（强杀 → 错误收敛），按徽标元素判定
        badge_after_kill = False
        deadline = asyncio.get_running_loop().time() + 45
        while asyncio.get_running_loop().time() < deadline:
            await page.wait_for_timeout(1500)
            probe = await page.evaluate("""() => ({
                badge: !!document.querySelector('.conversation-list-item__status-error'),
chatError: document.body.innerText.includes('中断')
                || document.body.innerText.includes('失败')
                || document.body.innerText.includes('错误'),
                elapsedVariant: document
                .querySelector('[data-testid="chat-panel-turn-elapsed"]')
                ?.getAttribute('data-variant'),
            })""")
            if probe.get("badge") or (probe.get("chatError") and probe.get("elapsedVariant") != "active"):
                badge_after_kill = bool(probe.get("badge"))
                logger.info("杀 worker 后:", probe, flush=True)
                break
        if not badge_after_kill:
            probe = await page.evaluate("""() => ({
                badge: !!document.querySelector('.conversation-list-item__status-error'),
                chatError: document.body.innerText.includes('中断')
                    || document.body.innerText.includes('失败')
                    || document.body.innerText.includes('错误'),
            })""")
            logger.info("杀 worker 后（超时兜底）:", probe, flush=True)
            badge_after_kill = bool(probe.get("badge"))
        await page.wait_for_timeout(60000)
        await page.reload(wait_until="networkidle", timeout=45000)
        await page.wait_for_timeout(4000)
        # 刷新后徽标持久：以 conversation-list-item__status-error 元素存在为准
        badge_after_refresh = False
        deadline = asyncio.get_running_loop().time() + 20
        while asyncio.get_running_loop().time() < deadline:
            probe = await page.evaluate("""() => ({
                badge: !!document.querySelector('.conversation-list-item__status-error'),
                bodyText: document.body.innerText.split(String.fromCharCode(10)).join(' | ').slice(0, 300),
            })""")
            if probe.get("badge"):
                badge_after_refresh = True
                logger.info("刷新后:", probe, flush=True)
                break
            await page.wait_for_timeout(1000)
        if not badge_after_refresh:
            logger.info("刷新后（超时兜底）:", probe, flush=True)
        logger.info("pageerrors total:", len(pageerrors), pageerrors[:2], flush=True)
        verdict = "PASS" if (badge_after_kill and badge_after_refresh) else "FAILED"
        logger.info(f"\n=== R-141 {verdict} === badge_after_kill={badge_after_kill} "
              f"badge_after_refresh={badge_after_refresh}", flush=True)
        await browser.close()

asyncio.run(main())
