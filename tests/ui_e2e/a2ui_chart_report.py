from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import socket
import subprocess
import time
import traceback
from datetime import datetime
from pathlib import Path
from typing import Any

from playwright.async_api import Page, async_playwright

from jiuwenswarm.server.runtime.a2ui.protocol import A2UIProtocolSpec

try:
    from .runtime_openjiuwen import resolve_browser_executable, terminate_process_tree
except ImportError:
    from runtime_openjiuwen import resolve_browser_executable, terminate_process_tree

REPO_ROOT = Path(__file__).resolve().parents[2]
WEB_DIR = REPO_ROOT / "jiuwenswarm" / "channels" / "web" / "frontend"
FIXTURE_SERVER = WEB_DIR / "tests" / "a2uiChartBrowserServer.mjs"


def chart_props(
    chart_type: str = "line",
    *,
    categories: list[str] | None = None,
    series: list[dict[str, Any]] | None = None,
    title: str = "Sales trend",
    **extra: Any,
) -> dict[str, Any]:
    return {
        "type": chart_type,
        "title": {"literalString": title},
        "categories": {
            "literalArray": ["Q1", "Q2", "Q3", "Q4"] if categories is None else categories
        },
        "series": {
            "literalArray": (
                [
                    {"name": "Sales", "data": [12, 18, 15, 25]},
                    {"name": "Costs", "data": [8, 11, 10, 14]},
                ]
                if series is None
                else series
            )
        },
        "legend": {"show": True, "position": "top"},
        "height": 320,
        **extra,
    }


def surface_messages(surface_id: str, props: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {"beginRendering": {"surfaceId": surface_id, "root": "root"}},
        {
            "surfaceUpdate": {
                "surfaceId": surface_id,
                "components": [{"id": "root", "component": {"Chart": props}}],
            }
        },
    ]


def data_value(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return {
            "valueMap": [
                {"key": str(key), **data_value(item)} for key, item in value.items()
            ]
        }
    if isinstance(value, list):
        return {
            "valueMap": [
                {"key": str(index), **data_value(item)}
                for index, item in enumerate(value)
            ]
        }
    if isinstance(value, bool):
        return {"valueBoolean": value}
    if isinstance(value, (int, float)):
        return {"valueNumber": value}
    if isinstance(value, str):
        return {"valueString": value}
    raise TypeError(f"Unsupported A2UI data value: {value!r}")


def data_message(surface_id: str, report: dict[str, Any]) -> dict[str, Any]:
    return {
        "dataModelUpdate": {
            "surfaceId": surface_id,
            "contents": [{"key": "report", **data_value(report)}],
        }
    }


def path_surface(surface_id: str, report: dict[str, Any]) -> list[dict[str, Any]]:
    props = {
        "type": "line",
        "title": {"path": "/report/title"},
        "categories": {"path": "/report/categories"},
        "series": {"path": "/report/series"},
        "legend": True,
    }
    return [*surface_messages(surface_id, props), data_message(surface_id, report)]


def report_data(offset: float = 0) -> dict[str, Any]:
    return {
        "title": "Live report",
        "categories": ["Mon", "Tue", "Wed"],
        "series": [{"name": "Visits", "data": [3 + offset, 6 + offset, 4 + offset]}],
    }


def tagged(messages: list[dict[str, Any]]) -> str:
    return f"<a2ui-json>\n{json.dumps(messages, ensure_ascii=False)}\n</a2ui-json>"


def pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


async def render(
    page: Page,
    content: str,
    *,
    message_id: str = "browser-fixture",
    disable_interaction: bool = True,
) -> None:
    await page.evaluate(
        "options => window.a2uiChartFixture.render(options)",
        {
            "content": content,
            "messageId": message_id,
            "disableInteraction": disable_interaction,
        },
    )


async def render_many(page: Page, messages: list[dict[str, Any]]) -> None:
    await page.evaluate(
        "messages => window.a2uiChartFixture.renderMany(messages)",
        messages,
    )


async def wait_charts(page: Page, count: int, timeout: int = 45000) -> None:
    await page.wait_for_function(
        """expected => {
          const charts = [...document.querySelectorAll('[data-testid="a2ui-chart"]')];
          return charts.length === expected && charts.every(
            chart => chart.dataset.shareImageRenderState === 'complete'
          );
        }""",
        arg=count,
        timeout=timeout,
    )


def canvas_script() -> str:
    return """canvas => {
      const context = canvas.getContext('2d');
      const pixels = context.getImageData(0, 0, canvas.width, canvas.height).data;
      let nonTransparent = 0;
      for (let index = 3; index < pixels.length; index += 401 * 4) {
        if (pixels[index] !== 0) nonTransparent += 1;
      }
      return {
        width: canvas.width,
        height: canvas.height,
        clientWidth: canvas.clientWidth,
        nonTransparent,
        dataUrl: canvas.toDataURL(),
      };
    }"""


async def canvas_snapshot(page: Page, index: int = 0) -> dict[str, Any]:
    return await page.locator('[data-testid="a2ui-chart"] canvas').nth(index).evaluate(
        canvas_script()
    )


def pixel_digest(snapshot: dict[str, Any]) -> str:
    return hashlib.sha256(snapshot["dataUrl"].encode("ascii")).hexdigest()


def assert_pixels(snapshot: dict[str, Any]) -> None:
    assert snapshot["width"] > 0 and snapshot["height"] > 0, snapshot
    assert snapshot["nonTransparent"] > 0, snapshot


async def screenshot(page: Page, report_dir: Path, name: str) -> str:
    path = report_dir / name
    await page.screenshot(path=str(path), full_page=True, animations="disabled")
    return path.name


async def run_browser(report_dir: Path) -> dict[str, Any]:
    spec = A2UIProtocolSpec("0.8")
    port = pick_free_port()
    origin = f"http://127.0.0.1:{port}"
    server_log_path = report_dir / "vite.log"
    env = dict(os.environ)
    env["A2UI_CHART_BROWSER_PORT"] = str(port)
    with server_log_path.open("w", encoding="utf-8") as server_log:
        server = subprocess.Popen(
            ["node", str(FIXTURE_SERVER)],
            cwd=WEB_DIR,
            env=env,
            stdout=server_log,
            stderr=subprocess.STDOUT,
            text=True,
        )
        playwright = None
        browser = None
        cases: list[dict[str, Any]] = []
        performance_results: list[dict[str, Any]] = []
        page_errors: list[str] = []
        console_errors: list[str] = []
        requests: list[str] = []
        blocked_external: list[str] = []
        try:
            # Playwright startup lives inside the try so a driver failure
            # cannot leak the Vite fixture server process.
            playwright = await async_playwright().start()
            browser = await playwright.chromium.launch(
                headless=True,
                executable_path=os.environ.get("A2UI_CHART_BROWSER_EXECUTABLE")
                or resolve_browser_executable(),
                args=["--no-sandbox", "--disable-dev-shm-usage"],
            )
            page = await browser.new_page(viewport={"width": 1280, "height": 900})
            page.on("pageerror", lambda error: page_errors.append(str(error)))
            page.on(
                "console",
                lambda message: console_errors.append(message.text)
                if message.type == "error" and "404" not in message.text
                else None,
            )
            page.on("request", lambda request: requests.append(request.url))

            async def block_external(route: Any) -> None:
                url = route.request.url
                if url.startswith(origin) or url.startswith(("data:", "blob:")):
                    await route.continue_()
                else:
                    blocked_external.append(url)
                    await route.abort()

            await page.route("**/*", block_external)
            await page.add_init_script(
                """(() => {
                  window.__chartLongTasks = [];
                  if (typeof PerformanceObserver === 'function') {
                    try {
                      const observer = new PerformanceObserver(list => {
                        for (const entry of list.getEntries()) {
                          window.__chartLongTasks.push({start: entry.startTime, duration: entry.duration});
                        }
                      });
                      observer.observe({entryTypes: ['longtask']});
                    } catch {}
                  }
                })()"""
            )
            deadline = time.monotonic() + 60
            while True:
                try:
                    response = await page.request.get(f"{origin}/a2ui-chart-browser.html")
                    if response.ok:
                        break
                except Exception:
                    pass
                if time.monotonic() >= deadline:
                    raise RuntimeError(f"Fixture server did not start; see {server_log_path}")
                await asyncio.sleep(0.2)
            await page.goto(f"{origin}/a2ui-chart-browser.html", wait_until="networkidle")
            await page.wait_for_function("typeof window.a2uiChartFixture === 'object'")

            async def run_case(name: str, callback: Any) -> None:
                started = time.monotonic()
                try:
                    details = await callback()
                    cases.append(
                        {
                            "name": name,
                            "status": "passed",
                            "durationMs": round((time.monotonic() - started) * 1000, 1),
                            "details": details or {},
                        }
                    )
                except Exception as error:
                    failure_screenshot = await screenshot(
                        page, report_dir, f"failure-{name}.png"
                    )
                    cases.append(
                        {
                            "name": name,
                            "status": "failed",
                            "durationMs": round((time.monotonic() - started) * 1000, 1),
                            "error": str(error),
                            "traceback": traceback.format_exc(),
                            "screenshot": failure_screenshot,
                        }
                    )

            async def lazy_and_three_types() -> dict[str, Any]:
                await render(page, "Plain **markdown** without a chart.")
                await page.wait_for_timeout(300)
                initial_echarts = [url for url in requests if "echarts" in url.lower()]
                assert not initial_echarts, initial_echarts[:10]
                # Separate blocks keep independent surfaces while exercising mixed content.
                content = "Mixed **markdown** content\n\n```mermaid\nflowchart LR\nA[Input] --> B[Chart]\n```\n"
                content += "\n".join(
                    tagged(surface_messages(chart_type, chart_props(chart_type, title=f"{chart_type} 示例")))
                    for chart_type in ("line", "bar", "column")
                )
                validation = spec.validate_response(content)
                assert validation.valid, validation.error
                await render(page, content)
                await wait_charts(page, 3)
                snapshots = [await canvas_snapshot(page, index) for index in range(3)]
                for snapshot in snapshots:
                    assert_pixels(snapshot)
                aria = await page.locator('[data-testid="a2ui-chart"]').evaluate_all(
                    "nodes => nodes.map(node => node.getAttribute('aria-label'))"
                )
                assert any("Line chart" in text for text in aria), aria
                assert any("Bar chart" in text for text in aria), aria
                assert any("Column chart" in text for text in aria), aria
                loaded_echarts = [url for url in requests if "echarts" in url.lower()]
                assert loaded_echarts, "Rendering did not request the ECharts runtime"
                await page.wait_for_timeout(500)
                image = await screenshot(page, report_dir, "three-types.png")
                return {
                    "aria": aria,
                    "pixels": [{key: value for key, value in item.items() if key != "dataUrl"} for item in snapshots],
                    "lazyRuntimeRequestCount": len(loaded_echarts),
                    "screenshot": image,
                }

            async def surface_updates() -> dict[str, Any]:
                initial = [
                    *path_surface("live", report_data()),
                    *path_surface("other", report_data(10)),
                ]
                assert spec.validate_response(tagged(initial)).valid
                await render(page, tagged(initial))
                await wait_charts(page, 2)
                before_first = await canvas_snapshot(page, 0)
                before_second = await canvas_snapshot(page, 1)
                await page.evaluate(
                    """() => {
                      window.__fixtureCanvases = [...document.querySelectorAll('[data-testid="a2ui-chart"] canvas')];
                      window.__shareTransitions = [];
                      const chart = document.querySelector('[data-testid="a2ui-chart"]');
                      window.__shareObserver = new MutationObserver(() => {
                        window.__shareTransitions.push(chart.dataset.shareImageRenderState);
                      });
                      window.__shareObserver.observe(chart, {
                        attributes: true,
                        attributeFilter: ['data-share-image-render-state'],
                      });
                    }"""
                )
                update = data_message("live", report_data(4))
                updated = [*initial, update]
                validation = spec.validate_response(tagged(updated))
                assert validation.valid, validation.error
                await render(page, tagged(updated))
                await wait_charts(page, 2)
                after_first = await canvas_snapshot(page, 0)
                after_second = await canvas_snapshot(page, 1)
                identity = await page.evaluate(
                    """() => {
                      const current = [...document.querySelectorAll('[data-testid="a2ui-chart"] canvas')];
                      return [current[0] === window.__fixtureCanvases[0], current[1] === window.__fixtureCanvases[1]];
                    }"""
                )
                assert identity == [True, True], identity
                assert pixel_digest(after_first) != pixel_digest(before_first)
                assert pixel_digest(after_second) == pixel_digest(before_second)
                transitions = await page.evaluate("window.__shareTransitions")
                assert "pending" in transitions and "complete" in transitions, transitions
                await page.evaluate("window.__shareObserver.disconnect()")
                await render(page, tagged([*updated, {"deleteSurface": {"surfaceId": "live"}}]))
                await wait_charts(page, 1)
                remaining = await canvas_snapshot(page, 0)
                assert pixel_digest(remaining) == pixel_digest(before_second)
                return {"canvasReused": identity, "shareTransitions": transitions}

            async def message_isolation() -> dict[str, Any]:
                first = path_surface("shared", report_data())
                second = path_surface("shared", report_data(20))
                entries = [
                    {
                        "content": tagged(first),
                        "messageId": "message-one",
                        "disableInteraction": True,
                    },
                    {
                        "content": tagged(second),
                        "messageId": "message-two",
                        "disableInteraction": True,
                    },
                ]
                await render_many(page, entries)
                await wait_charts(page, 2)
                before = [await canvas_snapshot(page, index) for index in range(2)]
                await page.evaluate(
                    "window.__messageCanvases = [...document.querySelectorAll('[data-testid=\"a2ui-chart\"] canvas')]"
                )
                entries[0]["content"] = tagged([*first, data_message("shared", report_data(7))])
                await render_many(page, entries)
                await wait_charts(page, 2)
                after = [await canvas_snapshot(page, index) for index in range(2)]
                identity = await page.evaluate(
                    """() => [...document.querySelectorAll('[data-testid="a2ui-chart"] canvas')]
                      .map((canvas, index) => canvas === window.__messageCanvases[index])"""
                )
                assert identity == [True, True]
                assert pixel_digest(after[0]) != pixel_digest(before[0])
                assert pixel_digest(after[1]) == pixel_digest(before[1])
                return {"canvasReused": identity, "sameSurfaceIdAcrossMessages": True}

            async def states_and_history() -> dict[str, Any]:
                historical = tagged(surface_messages("history", chart_props()))
                await render(page, historical)
                await wait_charts(page, 1)
                original = pixel_digest(await canvas_snapshot(page))
                await render(page, "No interface")
                await page.wait_for_timeout(100)
                await render(page, historical)
                await wait_charts(page, 1)
                restored = pixel_digest(await canvas_snapshot(page))
                assert restored == original, "History restore produced different pixels"
                mixed = "\n".join(
                    [
                        tagged(surface_messages("valid-state", chart_props())),
                        tagged(
                            surface_messages(
                                "empty-state",
                                chart_props(categories=[], series=[]),
                            )
                        ),
                        tagged(
                            surface_messages(
                                "invalid-state",
                                {**chart_props(), "option": {"series": []}},
                            )
                        ),
                    ]
                )
                await render(page, mixed)
                await wait_charts(page, 3)
                variants = await page.locator('[data-testid="a2ui-chart"]').evaluate_all(
                    "nodes => nodes.map(node => node.dataset.variant)"
                )
                assert variants == ["ready", "empty", "error"], variants
                await render(page, "<a2ui-json>{broken json</a2ui-json>")
                await page.wait_for_timeout(200)
                assert await page.locator('[data-testid="a2ui-chart"]').count() == 0
                assert "interface cannot be displayed" in await page.locator("body").inner_text()
                return {"historyPixelsIdentical": True, "variants": variants}

            async def interaction_theme_resize_security() -> dict[str, Any]:
                await page.evaluate("window.__chartXss = 0")
                malicious = chart_props(
                    title="<script>window.__chartXss=1</script>",
                    categories=["<img src=x onerror=window.__chartXss=2>", "负数", "零"],
                    series=[
                        {
                            "name": "<svg onload=window.__chartXss=3>",
                            "data": [-10, 0, 10],
                        }
                    ],
                    xAxis={"title": {"literalString": "javascript:alert(1)"}},
                )
                content = tagged(surface_messages("security", malicious))
                validation = spec.validate_response(content)
                assert validation.valid, validation.error
                await render(page, content, disable_interaction=False)
                await wait_charts(page, 1)
                canvas = page.locator('[data-testid="a2ui-chart"] canvas').first
                before_hover = pixel_digest(await canvas_snapshot(page))
                await canvas.hover(position={"x": 300, "y": 170})
                await page.wait_for_timeout(250)
                after_hover = pixel_digest(await canvas_snapshot(page))
                assert after_hover != before_hover, "Tooltip did not change the real canvas"
                await canvas.click(position={"x": 420, "y": 15})
                assert await page.evaluate("window.a2uiChartFixture.actionCount()") == 0
                before_theme = pixel_digest(await canvas_snapshot(page))
                await page.evaluate("window.a2uiChartFixture.setTheme('dark')")
                await page.wait_for_timeout(500)
                assert pixel_digest(await canvas_snapshot(page)) != before_theme
                await page.evaluate("window.a2uiChartFixture.setWidth(480)")
                await page.wait_for_function(
                    "document.querySelector('[data-testid=\"a2ui-chart\"] canvas').clientWidth < 500"
                )
                await page.evaluate("window.a2uiChartFixture.setLocale('zh')")
                await page.wait_for_function(
                    "document.querySelector('[data-testid=\"a2ui-chart\"]').getAttribute('aria-label').includes('折线图')"
                )
                assert await page.evaluate("window.__chartXss") == 0
                dangerous_dom = await page.locator('[data-testid="a2ui-chart"]').evaluate(
                    "node => node.querySelectorAll('script, img, iframe, object, embed').length"
                )
                assert dangerous_dom == 0
                assert not [url for url in blocked_external if "example" in url or "javascript" in url]
                await page.set_viewport_size({"width": 390, "height": 844})
                await page.evaluate("window.a2uiChartFixture.setWidth(360)")
                await page.wait_for_timeout(300)
                overflow = await page.evaluate(
                    "document.documentElement.scrollWidth > document.documentElement.clientWidth"
                )
                if overflow:
                    offenders = await page.evaluate(
                        """() => [...document.querySelectorAll('body *')].map(node => {
                          const rect = node.getBoundingClientRect();
                          return {
                            tag: node.tagName,
                            className: String(node.className),
                            testId: node.getAttribute('data-testid'),
                            left: rect.left,
                            right: rect.right,
                            width: rect.width,
                            scrollWidth: node.scrollWidth,
                            clientWidth: node.clientWidth,
                          };
                        }).filter(item => item.right > document.documentElement.clientWidth + 1 || item.scrollWidth > item.clientWidth + 1)"""
                    )
                    raise AssertionError(f"Mobile fixture has horizontal overflow: {offenders}")
                image = await screenshot(page, report_dir, "dark-mobile-security.png")
                await page.set_viewport_size({"width": 1280, "height": 900})
                await page.evaluate("window.a2uiChartFixture.setLocale('en')")
                await page.evaluate("window.a2uiChartFixture.setTheme('light')")
                return {"xss": False, "actions": 0, "mobileOverflow": overflow, "screenshot": image}

            async def performance_limits() -> dict[str, Any]:
                for point_count, series_count, categories_count in (
                    (100, 1, 100),
                    (1000, 1, 1000),
                    (10000, 5, 2000),
                ):
                    categories = [f"C{index}" for index in range(categories_count)]
                    series = [
                        {
                            "name": f"S{series_index}",
                            "data": [
                                ((point_index + series_index) % 101) - 50
                                for point_index in range(categories_count)
                            ],
                        }
                        for series_index in range(series_count)
                    ]
                    assert point_count == series_count * categories_count
                    messages = surface_messages(
                        "performance",
                        chart_props(categories=categories, series=series, title=f"{point_count} points"),
                    )
                    started = await page.evaluate("performance.now()")
                    await render(page, tagged(messages), message_id="performance")
                    await wait_charts(page, 1, timeout=60000)
                    first_paint_ms = await page.evaluate("start => performance.now() - start", started)
                    snapshot = await canvas_snapshot(page)
                    assert_pixels(snapshot)
                    await page.evaluate(
                        "window.__performanceCanvas = document.querySelector('[data-testid=\"a2ui-chart\"] canvas')"
                    )
                    series[0]["data"][-1] += 1
                    update_started = await page.evaluate("performance.now()")
                    await render(
                        page,
                        tagged(surface_messages("performance", chart_props(categories=categories, series=series, title=f"{point_count} points"))),
                        message_id="performance",
                    )
                    await wait_charts(page, 1, timeout=60000)
                    update_ms = await page.evaluate("start => performance.now() - start", update_started)
                    reused = await page.evaluate(
                        "window.__performanceCanvas === document.querySelector('[data-testid=\"a2ui-chart\"] canvas')"
                    )
                    assert reused
                    metrics = await page.evaluate(
                        """() => ({
                          longTasks: window.__chartLongTasks.splice(0),
                          memory: performance.memory ? {
                            usedJSHeapSize: performance.memory.usedJSHeapSize,
                            totalJSHeapSize: performance.memory.totalJSHeapSize,
                          } : null,
                        })"""
                    )
                    performance_results.append(
                        {
                            "points": point_count,
                            "firstPaintMs": round(first_paint_ms, 1),
                            "updateMs": round(update_ms, 1),
                            "canvasReused": reused,
                            **metrics,
                        }
                    )
                oversized_series = [
                    {"name": f"S{index}", "data": [1] * 2000} for index in range(6)
                ]
                oversized = chart_props(
                    categories=[f"C{index}" for index in range(2000)],
                    series=oversized_series,
                )
                await render(page, tagged(surface_messages("oversized", oversized)))
                await wait_charts(page, 1)
                variant = await page.locator('[data-testid="a2ui-chart"]').get_attribute("data-variant")
                assert variant == "error", variant
                assert await page.evaluate("1 + 1") == 2
                # Snapshot: later cases keep appending to performance_results.
                return {"measurements": list(performance_results), "oversizedVariant": variant}

            async def extended_types() -> dict[str, Any]:
                pie = chart_props(
                    "pie",
                    categories=["North", "South", "East", "West"],
                    series=[{"name": "Share", "data": [40, 25, 20, 15]}],
                    title="Region share",
                )
                scatter = chart_props(
                    "scatter",
                    categories=[],
                    series=[
                        {"name": "API", "data": [[12, 3], [20, 7], [8, 1]]},
                        {"name": "Web", "data": [[5, 2], [30, 9]]},
                    ],
                    title="Latency vs errors",
                )
                area = chart_props("area", title="Stacked visits", stacked=True)
                content = "\n".join(
                    tagged(surface_messages(name, props))
                    for name, props in (("pie", pie), ("scatter", scatter), ("area", area))
                )
                validation = spec.validate_response(content)
                assert validation.valid, validation.error
                await render(page, content)
                await wait_charts(page, 3)
                snapshots = [await canvas_snapshot(page, index) for index in range(3)]
                for snapshot in snapshots:
                    assert_pixels(snapshot)
                aria = await page.locator('[data-testid="a2ui-chart"]').evaluate_all(
                    "nodes => nodes.map(node => node.getAttribute('aria-label'))"
                )
                assert any("Pie chart" in text for text in aria), aria
                assert any("Scatter chart" in text for text in aria), aria
                assert any("Area chart" in text for text in aria), aria
                await page.wait_for_timeout(500)
                image = await screenshot(page, report_dir, "extended-types.png")
                return {
                    "aria": aria,
                    "pixels": [{key: value for key, value in item.items() if key != "dataUrl"} for item in snapshots],
                    "screenshot": image,
                }

            async def gaps_and_numeric_strings() -> dict[str, Any]:
                props = chart_props(
                    "line",
                    categories=["Mon", "Tue", "Wed", "Thu", "Fri"],
                    series=[{"name": "Visits", "data": [10, None, "30", "2.5e1", 22]}],
                    title="Gaps and numeric strings",
                )
                content = tagged(surface_messages("gaps", props))
                validation = spec.validate_response(content)
                assert validation.valid, validation.error
                await render(page, content)
                await wait_charts(page, 1)
                snapshot = await canvas_snapshot(page)
                assert_pixels(snapshot)
                return {"pixels": {key: value for key, value in snapshot.items() if key != "dataUrl"}}

            async def type_hot_switch() -> dict[str, Any]:
                line_messages = surface_messages("switch", chart_props("line", title="Switch"))
                assert spec.validate_response(tagged(line_messages)).valid
                await render(page, tagged(line_messages), message_id="hot-switch")
                await wait_charts(page, 1)
                await page.evaluate(
                    "window.__switchCanvas = document.querySelector('[data-testid=\"a2ui-chart\"] canvas')"
                )
                before = await canvas_snapshot(page)
                assert_pixels(before)

                pie_messages = surface_messages(
                    "switch",
                    chart_props(
                        "pie",
                        title="Switch",
                        series=[{"name": "Share", "data": [35, 30, 20, 15]}],
                    ),
                )
                assert spec.validate_response(tagged(pie_messages)).valid
                await render(page, tagged(pie_messages), message_id="hot-switch")
                await wait_charts(page, 1)
                after = await canvas_snapshot(page)
                assert_pixels(after)
                reused = await page.evaluate(
                    "window.__switchCanvas === document.querySelector('[data-testid=\"a2ui-chart\"] canvas')"
                )
                assert reused, "type switch must reuse the same canvas instance"
                assert pixel_digest(after) != pixel_digest(before)
                aria = await page.locator('[data-testid="a2ui-chart"]').get_attribute("aria-label")
                assert aria and "Pie chart" in aria, aria
                return {"canvasReused": reused}

            async def scatter_performance() -> dict[str, Any]:
                series = [
                    {
                        "name": f"S{series_index}",
                        "data": [
                            [point_index % 500, ((point_index + series_index) % 101) - 50]
                            for point_index in range(2000)
                        ],
                    }
                    for series_index in range(2)
                ]
                messages = surface_messages(
                    "scatter-performance",
                    chart_props("scatter", categories=[], series=series, title="4000 scatter points"),
                )
                assert spec.validate_response(tagged(messages)).valid
                started = await page.evaluate("performance.now()")
                await render(page, tagged(messages), message_id="scatter-performance")
                await wait_charts(page, 1, timeout=60000)
                first_paint_ms = await page.evaluate("start => performance.now() - start", started)
                snapshot = await canvas_snapshot(page)
                assert_pixels(snapshot)
                metrics = await page.evaluate(
                    """() => ({
                      longTasks: window.__chartLongTasks.splice(0),
                      memory: performance.memory ? {
                        usedJSHeapSize: performance.memory.usedJSHeapSize,
                        totalJSHeapSize: performance.memory.totalJSHeapSize,
                      } : null,
                    })"""
                )
                performance_results.append(
                    {
                        "points": 4000,
                        "kind": "scatter",
                        "firstPaintMs": round(first_paint_ms, 1),
                        **metrics,
                    }
                )
                return {"firstPaintMs": round(first_paint_ms, 1)}

            await run_case("lazy-three-types", lazy_and_three_types)
            await run_case("extended-types", extended_types)
            await run_case("gaps-and-numeric-strings", gaps_and_numeric_strings)
            await run_case("type-hot-switch", type_hot_switch)
            await run_case("surface-updates", surface_updates)
            await run_case("message-isolation", message_isolation)
            await run_case("states-history", states_and_history)
            await run_case("interaction-theme-resize-security", interaction_theme_resize_security)
            await run_case("performance-limits", performance_limits)
            await run_case("scatter-performance", scatter_performance)
            return {
                "browserVersion": browser.version,
                "cases": cases,
                "performance": performance_results,
                "pageErrors": page_errors,
                "consoleErrors": console_errors,
                "blockedExternalRequests": blocked_external,
                "requestCount": len(requests),
            }
        finally:
            if browser is not None:
                await browser.close()
            if playwright is not None:
                await playwright.stop()
            terminate_process_tree(server)


def write_report(report_dir: Path, result: dict[str, Any]) -> None:
    failed = [case for case in result["cases"] if case["status"] == "failed"]
    # Console errors fail the run too; the benign 404 noise is already filtered
    # out when collecting them.
    result["status"] = (
        "failed"
        if failed or result["pageErrors"] or result["consoleErrors"]
        else "passed"
    )
    result["head"] = subprocess.check_output(
        ["git", "-C", str(REPO_ROOT), "rev-parse", "HEAD"], text=True
    ).strip()
    result["limitations"] = [
        "This is a deterministic A2UI fixture, not a real-model/Gateway conversation.",
        "This run covers only the recorded browser version; other supported versions require their own runs.",
        "Performance numbers are observations on this machine, not an SLA.",
    ]
    (report_dir / "report.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    lines = [
        "# A2UI Chart browser report",
        "",
        f"- Status: {result['status']}",
        f"- Browser: {result['browserVersion']}",
        f"- HEAD: {result['head']}",
        "",
        "## Cases",
        "",
    ]
    for case in result["cases"]:
        lines.append(f"- {case['name']}: {case['status']} ({case['durationMs']} ms)")
        if case["status"] == "failed":
            lines.append(f"  - {case['error']}")
    lines.extend(["", "## Performance", ""])
    for item in result["performance"]:
        lines.append(
            f"- {item['points']} points"
            + (f" ({item['kind']})" if item.get("kind") else "")
            + f": first {item['firstPaintMs']} ms, "
            f"update {item.get('updateMs', '-')} ms, canvas reused={item.get('canvasReused', '-')}"
        )
    lines.extend(
        [
            "",
            "## Limitations",
            "",
            *[f"- {item}" for item in result["limitations"]],
            "",
        ]
    )
    (report_dir / "report.md").write_text("\n".join(lines), encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report-dir", type=Path)
    args = parser.parse_args()
    report_dir = args.report_dir or (
        REPO_ROOT
        / "tests"
        / "ui_e2e"
        / "artifacts"
        / f"a2ui-chart-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
    )
    report_dir.mkdir(parents=True, exist_ok=True)
    result = asyncio.run(run_browser(report_dir.resolve()))
    write_report(report_dir.resolve(), result)
    print(json.dumps({"status": result["status"], "report": str(report_dir.resolve())}))
    return 0 if result["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
