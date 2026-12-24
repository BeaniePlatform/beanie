"""Feature and browser tests for Admin Analysis beanie.charts integration (#1394)."""

from __future__ import annotations

import ast
import os
import re
import socket
import threading
import time
from collections.abc import Callable
from html import unescape
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import quote

import pytest
import uvicorn
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie.fields import Indexed
from beanie.platform.admin import AdminConfig, NotebookMode, create_admin_app
from tests.support.admin import KEY
from tests.support.database import init_on, server_dsn
from tests.support.notebook_runner import use_local_notebooks
from tests.support.servers import LOCALHOST

pytestmark = pytest.mark.feature

_REAL_PLAYWRIGHT_CACHE = os.environ.get(
    "PLAYWRIGHT_BROWSERS_PATH",
    str(Path.home() / ".cache" / "ms-playwright"),
)


class ChartSale(Document):
    region: Annotated[str, Indexed()]
    tier: str
    day: int
    units: int
    revenue: float

    class Settings:
        name = "chart_sales"


def _extract_python(html: str) -> str:
    found = re.search(
        r'<pre[^>]*id="analysis-python"[^>]*>(.*?)</pre>',
        html,
        re.DOTALL,
    )
    assert found is not None, "no #analysis-python block found"
    return unescape(re.sub(r"<[^>]+>", "", found.group(1)))


def _extract_notebook_code(html: str) -> str:
    found = re.search(
        r'<input type="hidden" name="code" value="([^"]*)"',
        html,
        re.DOTALL,
    )
    assert found is not None, "no notebook hidden code input found"
    return unescape(found.group(1))


async def _seed(db: AsyncDatabase[Any]) -> None:
    await init_on(db, ChartSale)
    rows = [
        ChartSale(region="North", tier="Gold", day=1, units=10, revenue=120.0),
        ChartSale(
            region="North", tier="Silver", day=2, units=15, revenue=180.0
        ),
        ChartSale(region="South", tier="Gold", day=3, units=20, revenue=250.0),
        ChartSale(
            region="South", tier="Silver", day=4, units=12, revenue=140.0
        ),
        ChartSale(region="East", tier="Gold", day=5, units=25, revenue=310.0),
        ChartSale(
            region="West", tier="Silver", day=6, units=18, revenue=210.0
        ),
    ]
    for row in rows:
        await row.insert()


@pytest.fixture
async def chart_client(
    make_client: Callable[..., Any],
    scratch_db: AsyncDatabase[Any],
    tmp_path: Path,
) -> Any:
    await _seed(scratch_db)
    client = await make_client(
        AdminConfig(
            key=KEY,
            notebook=NotebookMode.LOCAL,
            notebook_uri=server_dsn(),
            notebook_folder=str(tmp_path),
        ),
        models=[ChartSale],
    )
    use_local_notebooks(client.app)
    return client


@pytest.mark.parametrize(
    "show, params, expected_call",
    [
        (
            "bar",
            {
                "s": "group|region|revenue=sum:revenue",
                "x": "region",
                "y": "revenue",
            },
            'chart.bar(rows, x="region", y="revenue")',
        ),
        (
            "barh",
            {
                "s": "group|region|revenue=sum:revenue",
                "x": "region",
                "y": "revenue",
            },
            'chart.barh(rows, x="region", y="revenue")',
        ),
        (
            "line",
            {"x": "day", "y": "revenue"},
            'chart.line(rows, x="day", y="revenue")',
        ),
        (
            "area",
            {"x": "day", "y": "revenue"},
            'chart.area(rows, x="day", y="revenue")',
        ),
        (
            "scatter",
            {"x": "units", "y": "revenue"},
            'chart.scatter(rows, x="units", y="revenue")',
        ),
        (
            "histogram",
            {"x": "revenue"},
            'chart.histogram(rows, x="revenue")',
        ),
        (
            "heatmap",
            {"x": "region", "y": "tier", "value": "revenue"},
            'chart.heatmap(rows, x="region", y="tier", value="revenue")',
        ),
    ],
)
async def test_all_seven_chart_types_render_real_svg_and_python_codegen(
    chart_client: Any,
    show: str,
    params: dict[str, str],
    expected_call: str,
) -> None:
    result_resp = await chart_client.get(
        "/c/chart_sales/analysis",
        params={"show": show, **params},
    )
    assert result_resp.status_code == 200
    html = result_resp.text
    assert f'data-beanie-chart="{show}"' in html
    assert '<svg class="bc-svg"' in html
    assert 'class="an-table"' not in html
    assert 'class="bar-fg"' not in html
    assert 'class="line-chart"' not in html

    py_resp = await chart_client.get(
        "/c/chart_sales/analysis",
        params={"show": show, "view": "python", **params},
    )
    assert py_resp.status_code == 200
    generated = _extract_python(py_resp.text)
    assert "from beanie import charts as chart" in generated
    assert expected_call in generated
    # Must parse as valid Python
    ast.parse(generated.replace("rows = await (", "rows = (", 1))
    # Notebook hidden code input also carries the real chart call
    notebook_code = _extract_notebook_code(py_resp.text)
    assert "from beanie import charts as chart" in notebook_code
    assert expected_call in notebook_code


async def test_show_as_card_lists_all_eight_options_with_human_labels(
    chart_client: Any,
) -> None:
    resp = await chart_client.get("/c/chart_sales/analysis")
    assert resp.status_code == 200
    html = resp.text
    for value, label in (
        ("table", "Table"),
        ("bar", "Bar"),
        ("barh", "Horizontal bar"),
        ("line", "Line"),
        ("area", "Area"),
        ("scatter", "Scatter"),
        ("histogram", "Histogram"),
        ("heatmap", "Heatmap"),
    ):
        assert f'<option value="{value}"' in html
        assert f">{label}</option>" in html
    assert 'name="value"' in html


@pytest.mark.parametrize(
    "params",
    [
        {"show": "histogram", "x": "region"},
        {"show": "bar", "x": "region", "y": "tier"},
        {"show": "scatter", "x": "region", "y": "revenue"},
        {"show": "heatmap", "x": "region", "y": "tier", "value": "region"},
        {"show": "bar", "x": "region", "y": "nonexistent"},
        {
            "s": "filter|revenue|below|0",
            "show": "bar",
            "x": "region",
            "y": "revenue",
        },
    ],
)
async def test_incompatible_chart_columns_or_empty_rows_never_500(
    chart_client: Any,
    params: dict[str, str],
) -> None:
    resp = await chart_client.get("/c/chart_sales/analysis", params=params)
    assert resp.status_code == 200
    assert '<div class="chart-card">' in resp.text
    assert '<svg class="bc-svg"' not in resp.text


async def test_playwright_analysis_show_as_charts_and_theme(
    scratch_db: AsyncDatabase[Any],
    monkeypatch: Any,
) -> None:
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", _REAL_PLAYWRIGHT_CACHE)
    await _seed(scratch_db)

    sock = socket.socket()
    sock.bind((LOCALHOST, 0))
    port = sock.getsockname()[1]
    sock.close()

    base_url = f"http://{LOCALHOST}:{port}"
    app = create_admin_app(
        AdminConfig(key=KEY),
        uri=server_dsn(),
        database_name=scratch_db.name,
        models=[ChartSale],
    )
    config = uvicorn.Config(app, host=LOCALHOST, port=port, log_level="error")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10.0
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.05)
    assert server.started

    console_errors: list[str] = []
    page_errors: list[str] = []

    try:
        async_playwright = pytest.importorskip(
            "playwright.async_api"
        ).async_playwright
        async with async_playwright() as p:
            browser = await p.chromium.launch()
            page = await browser.new_page(
                viewport={"width": 1280, "height": 900}
            )
            page.on(
                "console",
                lambda msg: console_errors.append(msg.text)
                if msg.type == "error"
                else None,
            )
            page.on("pageerror", lambda err: page_errors.append(str(err)))

            grouped = quote("group|region|revenue=sum:revenue")
            await page.goto(f"{base_url}/c/chart_sales/analysis?key={KEY}")
            await page.wait_for_load_state("networkidle")
            await page.goto(f"{base_url}/c/chart_sales/analysis?s={grouped}")
            await page.wait_for_load_state("networkidle")

            async def switch_chart(
                kind: str,
                *,
                x: str | None = None,
                y: str | None = None,
            ) -> None:
                show_card = page.locator(".step-card", has_text="Show as")
                details = show_card.locator("details.step-kind")
                if not await details.evaluate("el => el.open"):
                    await details.locator("> summary").click()
                await show_card.locator('select[name="show"]').select_option(
                    kind
                )
                if kind == "histogram":
                    assert await show_card.locator(
                        '[data-show-axis="x"]'
                    ).is_visible()
                    assert not await show_card.locator(
                        '[data-show-axis="y"]'
                    ).is_visible()
                    assert not await show_card.locator(
                        '[data-show-axis="value"]'
                    ).is_visible()
                if x is not None:
                    x_input = show_card.locator('input[name="x"]')
                    await x_input.fill(x)
                    await x_input.press("Escape")
                if y is not None:
                    y_input = show_card.locator('input[name="y"]')
                    await y_input.fill(y)
                    await y_input.press("Escape")
                await show_card.locator('button[type="submit"]').click()
                await page.wait_for_url(re.compile(rf"show={kind}"))
                await page.wait_for_load_state("networkidle")

                fig = page.locator(f'figure.bc[data-beanie-chart="{kind}"]')
                assert await fig.count() == 1
                svg = fig.locator("svg.bc-svg")
                assert await svg.is_visible()
                box = await svg.bounding_box()
                assert box is not None
                assert box["width"] > 200
                assert box["height"] > 100
                overflow = await page.evaluate(
                    "() => document.documentElement.scrollWidth > document.documentElement.clientWidth"
                )
                assert not overflow, f"horizontal overflow on {kind}"

            # Switch Show as -> Bar
            await switch_chart("bar", x="region", y="revenue")
            # Switch Show as -> Line (on ungrouped numeric day vs revenue)
            await page.goto(f"{base_url}/c/chart_sales/analysis?key={KEY}")
            await page.wait_for_load_state("networkidle")
            await switch_chart("line", x="day", y="revenue")
            # Switch Show as -> Histogram
            await switch_chart("histogram", x="revenue")

            # Verify dark & light theme CSS tokens on chart
            await page.evaluate(
                '() => document.documentElement.setAttribute("data-theme", "dark")'
            )
            dark_surface = await page.evaluate(
                '() => getComputedStyle(document.documentElement).getPropertyValue("--bc-surface").trim()'
            )
            assert dark_surface == "#1c1818"

            await page.evaluate(
                '() => document.documentElement.setAttribute("data-theme", "light")'
            )
            light_surface = await page.evaluate(
                '() => getComputedStyle(document.documentElement).getPropertyValue("--bc-surface").trim()'
            )
            assert light_surface == "#ffffff"

            await browser.close()
    finally:
        server.should_exit = True
        thread.join(timeout=5.0)

    assert console_errors == [], f"console errors: {console_errors}"
    assert page_errors == [], f"page errors: {page_errors}"
