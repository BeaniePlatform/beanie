"""BEANI-2342: the panel draws the charts of notebooks and query pages with
the one chart engine. It serves the script and the style of the engine from
its own address (the policy of the panel is 'self' for both) and gives every
chart of a page its own id."""

from __future__ import annotations

import json
import re
from importlib import resources
from typing import Any

import pytest
from bson.decimal128 import Decimal128
from pydantic import ConfigDict
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie.notebook._limits import NotebookLimits
from beanie.platform.admin import AdminConfig, NotebookMode
from beanie.platform.admin._notebooks import CHART_MIME, clean_chart
from beanie.platform.admin._notebooks import _ipynb_output as ipynb_output
from beanie.platform.admin._security import csrf_token
from tests.support.admin import KEY
from tests.support.database import init_on, server_dsn

pytestmark = pytest.mark.feature


class OrdersRow(Document):
    model_config = ConfigDict(extra="allow")

    class Settings:
        name = "orders"


MODELS: tuple[type[Document], ...] = (OrdersRow,)


@pytest.fixture
async def admin_models(
    scratch_db: AsyncDatabase[Any],
) -> tuple[type[Document], ...]:
    await init_on(scratch_db, *MODELS, skip_indexes=True)
    return MODELS


STATIC = resources.files("beanie.charts") / "static"
TOKEN = {"X-CSRF-Token": csrf_token(KEY)}
FIGURE_ID = re.compile(r'<figure[^>]*data-beanie-chart[^>]*\sid="([^"]+)"')


def local(dsn: str) -> AdminConfig:
    return AdminConfig(key=KEY, notebook=NotebookMode.LOCAL, notebook_uri=dsn)


def chart_data(
    *,
    kind: str = "bar",
    title: str | None = "Sales",
    labels: list[Any] | None = None,
    values: list[Any] | None = None,
    options: dict[str, Any] | None = None,
) -> dict[str, Any]:
    opts: dict[str, Any] = {}
    if title is not None:
        opts["title"] = title
    if options:
        opts.update(options)
    if kind == "hist":
        return {
            "kind": "hist",
            "x": "value",
            "columns": {
                "value": [1.0, 2.0, 2.0, 3.0] if values is None else values
            },
            "options": {"bins": 2, **opts},
        }
    return {
        "kind": kind,
        "x": "label",
        "y": "value",
        "columns": {
            "label": ["a", "b"] if labels is None else labels,
            "value": [1.0, 2.0] if values is None else values,
        },
        "options": opts,
    }


def chart_output(chart: dict[str, Any]) -> dict[str, Any]:
    return {
        "output_type": "display_data",
        "metadata": {},
        "data": {CHART_MIME: chart, "text/plain": "chart"},
    }


def text_output(text: str) -> dict[str, Any]:
    return {
        "output_type": "stream",
        "name": "stdout",
        "text": text,
    }


def notebook_of_cells(cells: dict[str, list[dict[str, Any]]]) -> bytes:
    """An .ipynb file; `cells` maps a cell id to its outputs."""
    return json.dumps(
        {
            "nbformat": 4,
            "nbformat_minor": 5,
            "metadata": {"beanie": {"format_version": 1, "title": "Charts"}},
            "cells": [
                {
                    "cell_type": "code",
                    "id": cell_id,
                    "execution_count": None,
                    "metadata": {},
                    "source": "1",
                    "outputs": outputs,
                }
                for cell_id, outputs in cells.items()
            ],
        }
    ).encode()


def notebook_with_charts(*charts: dict[str, Any]) -> bytes:
    return notebook_of_cells({"a": [chart_output(c) for c in charts]})


async def page_of(client: Any, raw: bytes) -> str:
    reply = await client.post(
        "/notebook/import",
        files={"file": ("book.ipynb", raw, "application/json")},
        headers=TOKEN,
    )
    assert reply.status_code == 303
    page = await client.get(reply.headers["location"])
    assert page.status_code == 200
    return page.text


@pytest.fixture
def options(scratch_db: AsyncDatabase[Any]) -> dict[str, Any]:
    return {"uri": server_dsn(), "database_name": scratch_db.name}


@pytest.mark.parametrize(
    "name, kind",
    [
        ("beanie-charts.css", "text/css"),
        ("beanie-charts.js", "javascript"),
    ],
)
async def test_the_panel_serves_the_files_of_the_engine(
    make_client, name, kind
):
    client = await make_client()
    reply = await client.get(f"/static/charts/{name}")
    assert reply.status_code == 200
    assert kind in reply.headers["content-type"]
    assert reply.content == (STATIC / name).read_bytes()
    assert "script-src 'self'" in reply.headers["content-security-policy"]
    assert "style-src 'self'" in reply.headers["content-security-policy"]
    assert reply.headers["x-content-type-options"] == "nosniff"


async def test_the_files_of_the_engine_need_the_key_like_every_file(
    make_client,
):
    client = await make_client(signed_in=False)
    reply = await client.get("/static/charts/beanie-charts.js")
    assert reply.status_code == 401


async def test_a_file_that_is_not_in_the_folder_of_the_engine_is_a_404(
    make_client,
):
    client = await make_client()
    for path in ("nothing.js", "..%2fadmin.css", "%2e%2e%2fadmin.css"):
        reply = await client.get(f"/static/charts/{path}")
        assert reply.status_code in (404, 400), path
        assert b"body{" not in reply.content


async def test_every_page_loads_the_style_and_the_script_of_the_engine(
    make_client,
):
    client = await make_client()
    page = await client.get("/")
    assert 'href="/static/charts/beanie-charts.css"' in page.text
    assert 'src="/static/charts/beanie-charts.js"' in page.text


async def test_two_charts_of_one_notebook_page_have_distinct_ids(
    make_client, options
):
    client = await make_client(local(options["uri"]), **options)
    raw = notebook_with_charts(chart_data(), chart_data())
    text = await page_of(client, raw)
    ids = FIGURE_ID.findall(text)
    assert len(ids) == 2
    assert len(set(ids)) == 2


async def test_a_notebook_chart_is_drawn_by_the_engine(make_client, options):
    client = await make_client(local(options["uri"]), **options)
    text = await page_of(client, notebook_with_charts(chart_data()))
    assert 'data-beanie-chart="bar"' in text


async def test_a_nan_in_an_imported_chart_is_a_gap_and_the_chart_is_drawn(
    make_client, options
):
    client = await make_client(local(options["uri"]), **options)
    data = chart_data(values=[1.0, None])
    text = await page_of(client, notebook_with_charts(data))
    assert 'data-beanie-chart="bar"' in text
    assert text.count('class="bc-bar"') == 1
    assert '<th scope="row">b</th><td></td>' in text


async def test_a_value_beyond_1e15_is_not_drawn(make_client, options):
    client = await make_client(local(options["uri"]), **options)
    data = chart_data(values=[1.0, 1e16])
    text = await page_of(client, notebook_with_charts(data))
    assert "data-beanie-chart" not in text


async def test_a_hostile_title_and_label_never_reach_the_page_as_markup(
    make_client, options
):
    hostile = "</script><script>alert(1)</script><img src=x onerror=1>"
    data = chart_data(title=hostile, labels=[hostile, "b"])
    client = await make_client(local(options["uri"]), **options)
    text = await page_of(client, notebook_with_charts(data))
    assert 'data-beanie-chart="bar"' in text
    assert "<script>alert(1)" not in text
    assert "<img src=x" not in text


@pytest.fixture
async def orders(scratch_db):
    await scratch_db["orders"].insert_many(
        [
            {"n": 3, "status": "late", "total": Decimal128("30.5")},
            {"n": 1, "status": "paid", "total": Decimal128("10.25")},
            {"n": 2, "status": "open", "total": Decimal128("20")},
        ]
    )
    return scratch_db


def show(client, kind, x, y):
    query = {
        "collection": "orders",
        "pipeline": [
            {"$project": {"_id": 0, "n": 1, "status": 1, "total": 1}}
        ],
        "show": {"as": kind, "x": x, "y": y},
    }
    return client.get("/c/orders/query", params={"q": json.dumps(query)})


async def test_bars_of_decimal128_money_are_drawn_by_the_engine(
    make_client, orders
):
    client = await make_client()
    reply = await show(client, "bars", "status", "total")
    assert reply.status_code == 200
    assert 'data-beanie-chart="bar"' in reply.text
    assert "30.5" in reply.text
    assert len(FIGURE_ID.findall(reply.text)) == 1


async def test_a_line_of_a_number_field_is_sorted_by_the_engine(
    make_client, orders
):
    client = await make_client()
    reply = await show(client, "line", "n", "total")
    assert 'data-beanie-chart="line"' in reply.text
    table = reply.text[reply.text.index("<caption>total by n</caption>") :]
    assert table.index(">10.25<") < table.index(">20.00<")
    assert table.index(">20.00<") < table.index(">30.50<")


async def test_a_chart_the_engine_refuses_says_why_with_its_reason(
    make_client, orders
):
    client = await make_client()
    reply = await show(client, "bars", "status", "status")
    assert reply.status_code == 200
    assert "cannot be drawn" in reply.text
    assert "a chart needs numbers" in reply.text
    assert "data-beanie-chart" not in reply.text


def test_a_nan_from_the_process_is_stored_as_a_gap():
    got = clean_chart(chart_data(values=[1.0, float("nan")]), NotebookLimits())
    assert got is not None
    assert got["columns"]["value"] == [1.0, None]


def test_a_gap_is_null_in_the_exported_chart_and_a_word_in_its_text():
    out = {
        "type": "chart",
        "kind": "bar",
        "x": "label",
        "y": "value",
        "columns": {"label": ["a", "b"], "value": [1.0, None]},
        "options": {"title": "t"},
    }
    data = ipynb_output(out, 1)["data"]
    assert data[CHART_MIME]["columns"]["value"] == [1.0, None]
    assert "b: gap" in "".join(data["text/plain"])


@pytest.mark.parametrize(
    "kind, drawn", [("line", "line"), ("bar", "bar"), ("hist", "histogram")]
)
async def test_the_kind_of_a_notebook_chart_picks_the_engine_chart(
    make_client, options, kind, drawn
):
    client = await make_client(local(options["uri"]), **options)
    data = chart_data(kind=kind)
    text = await page_of(client, notebook_with_charts(data))
    assert f'data-beanie-chart="{drawn}"' in text


async def test_the_chart_of_a_query_page_has_the_id_query_chart(
    make_client, orders
):
    client = await make_client()
    reply = await show(client, "bars", "status", "total")
    assert FIGURE_ID.findall(reply.text) == ["query-chart"]


async def test_charts_at_the_same_place_of_different_cells_have_distinct_ids(
    make_client, options
):
    long_id = "c" * 64
    cells = {
        cell: [chart_output(chart_data()), chart_output(chart_data())]
        for cell in ("a", "b", "a-1", "a_1", long_id, "c" * 63)
    }
    client = await make_client(local(options["uri"]), **options)
    text = await page_of(client, notebook_of_cells(cells))
    ids = FIGURE_ID.findall(text)
    assert len(ids) == 12
    assert len(set(ids)) == 12
    assert all(re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,63}", i) for i in ids)


REFUSED = [
    pytest.param(
        chart_data(labels=["a", "a"]), "the same x value twice", id="duplicate"
    ),
    pytest.param(
        chart_data(values=[1.0, 1e-7]), "scale the data first", id="tiny"
    ),
    pytest.param(
        chart_data(values=[1.0, 2e15]), "scale the data first", id="huge"
    ),
    pytest.param(
        chart_data(values=[None, None]), "no numbers to draw", id="no-number"
    ),
    pytest.param(
        chart_data(values=[True, 2.0]), "a chart needs numbers", id="bool"
    ),
]


@pytest.mark.parametrize("data, reason", REFUSED)
async def test_a_chart_the_engine_refuses_shows_the_reason_in_its_place(
    make_client, options, data, reason
):
    client = await make_client(local(options["uri"]), **options)
    outputs = [
        chart_output(chart_data()),
        chart_output(data),
        text_output("still here"),
    ]
    text = await page_of(client, notebook_of_cells({"a": outputs}))
    assert "The chart cannot be drawn:" in text
    assert reason in text
    assert "still here" in text
    assert len(FIGURE_ID.findall(text)) == 1


async def test_an_output_that_is_not_a_chart_at_all_is_dropped_without_a_note(
    make_client, options
):
    data = chart_data(kind="pie")
    client = await make_client(local(options["uri"]), **options)
    text = await page_of(client, notebook_with_charts(data))
    assert "cannot be drawn" not in text
    assert "data-beanie-chart" not in text
