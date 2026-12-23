"""Charts input-container parity, date/datetime axis sorting & mixed types,
and live MongoDB Decimal128 rendering across chart kinds (FC-34, FC-69, FC-70)."""

from __future__ import annotations

import datetime as dt
import xml.etree.ElementTree as ET
from decimal import Decimal

import pandas as pd
import polars as pl
import pyarrow as pa
import pytest
from bson import Decimal128

from beanie import Document, charts
from beanie.exceptions import ChartError
from beanie.queries import Frame
from tests.support.database import init

pytestmark = pytest.mark.scenario


class DecimalMetric(Document):
    x: Decimal
    y: Decimal
    sz: Decimal
    cat: str
    row_g: str
    panel: str


def test_five_input_containers_produce_identical_svg_and_html():
    """FC-34: list[dict], dict[str, list], pandas, polars, pyarrow parity."""
    days = [dt.date(2026, 3, 1), dt.date(2026, 3, 2), dt.date(2026, 3, 3)]
    revenues = [100.0, 250.5, 175.0]

    list_of_dicts = [
        {"day": d, "revenue": r} for d, r in zip(days, revenues, strict=True)
    ]
    dict_of_lists = {"day": days, "revenue": revenues}
    pandas_df = pd.DataFrame(dict_of_lists)
    polars_df = pl.DataFrame(dict_of_lists)
    arrow_tbl = pa.Table.from_pydict(dict_of_lists)

    containers = [
        list_of_dicts,
        dict_of_lists,
        pandas_df,
        polars_df,
        arrow_tbl,
    ]
    for builder in (charts.line, charts.bar):
        expected_svg = builder(list_of_dicts, x="day", y="revenue").svg()
        expected_html = builder(list_of_dicts, x="day", y="revenue").html(
            id="same"
        )
        for container in containers[1:]:
            built = builder(container, x="day", y="revenue")
            assert built.svg() == expected_svg
            assert built.html(id="same") == expected_html


@pytest.mark.parametrize("builder", [charts.line, charts.area])
def test_date_sorting_mixed_date_datetime_and_duplicate_x_error(builder):
    """FC-69: unsorted dates, mixed date/datetime, and duplicate x error."""
    # (a) Unsorted dates sort chronologically with no zig-zag
    unsorted = [
        {"day": dt.date(2026, 3, 3), "v": 30.0},
        {"day": dt.date(2026, 3, 1), "v": 10.0},
        {"day": dt.date(2026, 3, 2), "v": 20.0},
    ]
    ordered = [
        {"day": dt.date(2026, 3, 1), "v": 10.0},
        {"day": dt.date(2026, 3, 2), "v": 20.0},
        {"day": dt.date(2026, 3, 3), "v": 30.0},
    ]
    got_unsorted = builder(unsorted, x="day", y="v")
    got_ordered = builder(ordered, x="day", y="v")
    assert got_unsorted.svg() == got_ordered.svg()
    assert got_unsorted.html(id="t") == got_ordered.html(id="t")

    # (b) Mixed date and datetime render cleanly on time axis
    mixed = [
        {"day": dt.date(2026, 3, 1), "v": 10.0},
        {"day": dt.datetime(2026, 3, 2, 12, 0), "v": 20.0},
    ]
    mixed_chart = builder(mixed, x="day", y="v")
    root = ET.fromstring(mixed_chart.svg())
    assert root.tag.endswith("svg")

    # (c) Duplicate x timestamp raises ChartError with hint "group the data first"
    dup = [
        {"day": dt.date(2026, 3, 1), "v": 10.0},
        {"day": dt.date(2026, 3, 1), "v": 15.0},
        {"day": dt.date(2026, 3, 2), "v": 20.0},
    ]
    with pytest.raises(ChartError, match="group the data first") as caught:
        builder(dup, x="day", y="v")
    assert "Group the data" in caught.value.beanie_hint


async def test_live_decimal128_rows_across_five_chart_kinds():
    """FC-70: Live MongoDB Decimal128 rows in scatter, heatmap, funnel, multiples, histogram."""
    async with init(DecimalMetric):
        seed = [
            (Decimal("1.0"), Decimal("10.5"), Decimal("2.0"), "A", "R1", "P1"),
            (Decimal("2.0"), Decimal("20.5"), Decimal("4.0"), "B", "R1", "P1"),
            (Decimal("1.0"), Decimal("15.0"), Decimal("3.0"), "A", "R2", "P2"),
            (Decimal("2.0"), Decimal("25.0"), Decimal("5.0"), "B", "R2", "P2"),
        ]
        for x, y, sz, cat, row_g, panel in seed:
            await DecimalMetric(
                x=x, y=y, sz=sz, cat=cat, row_g=row_g, panel=panel
            ).insert()

        rows = await Frame(DecimalMetric).sort("panel", "x").to_list()
        assert all(isinstance(r["x"], Decimal128) for r in rows)
        assert all(isinstance(r["y"], Decimal128) for r in rows)
        assert all(isinstance(r["sz"], Decimal128) for r in rows)

        float_rows = [
            {
                **r,
                "x": float(r["x"].to_decimal()),
                "y": float(r["y"].to_decimal()),
                "sz": float(r["sz"].to_decimal()),
            }
            for r in rows
        ]

        # 1. scatter with size=
        assert charts.scatter(rows, x="x", y="y", size="sz").html(
            id="s"
        ) == charts.scatter(float_rows, x="x", y="y", size="sz").html(id="s")

        # 2. heatmap
        assert charts.heatmap(rows, x="cat", y="row_g", value="y").html(
            id="h"
        ) == charts.heatmap(float_rows, x="cat", y="row_g", value="y").html(
            id="h"
        )

        # 3. funnel (unique categories from R1)
        r1_rows = [r for r in rows if r["row_g"] == "R1"]
        r1_floats = [r for r in float_rows if r["row_g"] == "R1"]
        assert charts.funnel(r1_rows, x="cat", y="y").html(
            id="f"
        ) == charts.funnel(r1_floats, x="cat", y="y").html(id="f")

        # 4. multiples
        assert charts.multiples(rows, x="x", y="y", by="panel").html(
            id="m"
        ) == charts.multiples(float_rows, x="x", y="y", by="panel").html(
            id="m"
        )

        # 5. histogram
        assert charts.histogram(rows, x="x", bins=3).html(
            id="hist"
        ) == charts.histogram(float_rows, x="x", bins=3).html(id="hist")
