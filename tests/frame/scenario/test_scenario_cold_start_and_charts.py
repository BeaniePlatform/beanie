"""Cold-start, window analytics, 9-chart-kind rendering, and facet/pivot/unpivot
end-to-end scenarios (FC-01, FC-04, FC-08, FC-71)."""

from __future__ import annotations

import datetime as dt
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from beanie import Document, agg, charts
from tests.support.database import init

pytestmark = pytest.mark.scenario


class Note(Document):
    title: str


class Sale(Document):
    region: str
    day: dt.datetime
    amount: float


class Metric(Document):
    day: dt.datetime
    region: str
    category: str
    step: str
    x: float
    y: float
    weight: float


class QuarterMetric(Document):
    region: str
    quarter: str
    channel: str
    amount: float


def _assert_valid_svg(svg: str) -> ET.Element:
    root = ET.fromstring(svg)
    assert root.tag.endswith("svg")
    assert "<script" not in svg.lower()
    return root


async def test_cold_start_empty_db_group_and_bar_chart(tmp_path: Path):
    """FC-01: Fresh empty DB -> empty frame -> insert -> group_by -> charts.bar."""
    async with init(Note):
        assert await Note.find().frame().to_list() == []
        assert await Note.find().frame().count().value() == 0

        for title in ("a", "b", "a"):
            await Note(title=title).insert()

        rows = (
            await Note.find()
            .frame()
            .group_by("title")
            .agg(n=agg.Count())
            .sort("title")
            .to_list()
        )
        assert rows == [{"title": "a", "n": 2}, {"title": "b", "n": 1}]

        chart = charts.bar(rows, x="title", y="n", title="Notes")
        svg = chart.svg()
        _assert_valid_svg(svg)
        assert "Notes" in svg

        html = chart.html()
        assert '<figure class="bc"' in html
        assert "bc-spec" in html
        assert "<table" in html

        out_path = tmp_path / "notes.svg"
        chart.save(out_path)
        assert out_path.read_text(encoding="utf-8") == svg


async def test_window_functions_and_multi_series_line_chart():
    """FC-04: Running sum, 3-row moving avg, dense rank, shift + charts.line."""
    async with init(Sale):
        east_amounts = [10.0, 20.0, 20.0, 40.0, 10.0]
        west_amounts = [5.0, 15.0, 10.0, 25.0, 25.0]
        for region, amounts in (
            ("east", east_amounts),
            ("west", west_amounts),
        ):
            for idx, amount in enumerate(amounts, start=1):
                await Sale(
                    region=region,
                    day=dt.datetime(2026, 3, idx),
                    amount=amount,
                ).insert()

        rows = (
            await Sale.find()
            .frame()
            .with_columns(
                running=agg.Sum(Sale.amount).over(
                    partition_by="region", sort="day", window="running"
                ),
                ma3=agg.Avg(Sale.amount).over(
                    partition_by="region", sort="day", window=agg.Rows(-2, 0)
                ),
                rank=agg.DenseRank().over(
                    partition_by="region", sort="-amount"
                ),
                prev=agg.Shift(Sale.amount, -1).over(
                    partition_by="region", sort="day"
                ),
            )
            .sort("region", "day")
            .to_list()
        )

        east = [
            (
                r["day"].day,
                r["running"],
                round(r["ma3"], 2),
                r["rank"],
                r["prev"],
            )
            for r in rows
            if r["region"] == "east"
        ]
        assert east == [
            (1, 10.0, 10.0, 3, None),
            (2, 30.0, 15.0, 2, 10.0),
            (3, 50.0, 16.67, 2, 20.0),
            (4, 90.0, 26.67, 1, 20.0),
            (5, 100.0, 23.33, 3, 40.0),
        ]

        west = [
            (
                r["day"].day,
                r["running"],
                round(r["ma3"], 2),
                r["rank"],
                r["prev"],
            )
            for r in rows
            if r["region"] == "west"
        ]
        assert west == [
            (1, 5.0, 5.0, 4, None),
            (2, 20.0, 10.0, 2, 5.0),
            (3, 30.0, 10.0, 3, 15.0),
            (4, 55.0, 16.67, 1, 10.0),
            (5, 80.0, 20.0, 1, 25.0),
        ]

        chart = charts.line(rows, x="day", y="running", color="region")
        svg = chart.svg()
        _assert_valid_svg(svg)
        html = chart.html()
        assert '<figure class="bc"' in html
        assert "east" in html
        assert "west" in html


async def test_all_nine_chart_kinds_from_live_frame_rows(tmp_path: Path):
    """FC-08: All 9 chart kinds from live Frame aggregations in SVG/HTML/PNG."""
    async with init(Metric):
        seed = [
            (1, "north", "alpha", "visit", 1.0, 10.0, 2.0),
            (2, "north", "alpha", "signup", 2.0, 14.0, 3.0),
            (3, "north", "beta", "buy", 3.0, 18.0, 4.0),
            (1, "south", "alpha", "visit", 1.5, 8.0, 1.5),
            (2, "south", "beta", "signup", 2.5, 12.0, 2.5),
            (3, "south", "beta", "buy", 3.5, 16.0, 3.5),
        ]
        for day, region, category, step, x, y, weight in seed:
            await Metric(
                day=dt.datetime(2026, 4, day),
                region=region,
                category=category,
                step=step,
                x=x,
                y=y,
                weight=weight,
            ).insert()

        by_day_region = (
            await Metric.find()
            .frame()
            .group_by("day", "region")
            .agg(total=agg.Sum(Metric.y))
            .sort("day", "region")
            .to_list()
        )
        by_category = (
            await Metric.find()
            .frame()
            .group_by("category")
            .agg(total=agg.Sum(Metric.y))
            .sort("category")
            .to_list()
        )
        raw_points = (
            await Metric.find()
            .frame()
            .select("x", "y", "weight", "region")
            .sort("x")
            .to_list()
        )
        by_region_cat = (
            await Metric.find()
            .frame()
            .group_by("region", "category")
            .agg(total=agg.Sum(Metric.y))
            .sort("region", "category")
            .to_list()
        )
        by_step = (
            await Metric.find()
            .frame()
            .group_by("step")
            .agg(total=agg.Sum(Metric.y))
            .sort("-total")
            .to_list()
        )

        built = [
            (
                "line",
                charts.line(by_day_region, x="day", y="total", color="region"),
            ),
            (
                "area",
                charts.area(by_day_region, x="day", y="total", color="region"),
            ),
            ("bar", charts.bar(by_category, x="category", y="total")),
            ("barh", charts.barh(by_category, x="category", y="total")),
            ("histogram", charts.histogram(raw_points, x="y", bins=3)),
            (
                "scatter",
                charts.scatter(raw_points, x="x", y="y", size="weight"),
            ),
            (
                "heatmap",
                charts.heatmap(
                    by_region_cat, x="category", y="region", value="total"
                ),
            ),
            ("funnel", charts.funnel(by_step, x="step", y="total")),
            (
                "multiples",
                charts.multiples(
                    by_day_region, x="day", y="total", by="region"
                ),
            ),
        ]

        for name, chart in built:
            for theme in ("light", "dark", "auto"):
                svg = chart.svg(theme=theme)
                _assert_valid_svg(svg)
                if theme == "auto":
                    assert "prefers-color-scheme: dark" in svg

            html = chart.html()
            assert '<figure class="bc"' in html

            png_bytes = chart.png(theme="dark", scale=2.0)
            assert png_bytes.startswith(b"\x89PNG\r\n\x1a\n")

            svg_file = tmp_path / f"{name}.svg"
            png_file = tmp_path / f"{name}.png"
            chart.save(svg_file)
            chart.save(png_file, theme="dark", scale=2.0)
            assert svg_file.read_text(encoding="utf-8") == chart.svg()
            assert png_file.read_bytes() == png_bytes


async def test_facet_pivot_unpivot_into_heatmap_and_multiples():
    """FC-71: facet(), pivot(), unpivot() feeding heatmap and multiples."""
    async with init(QuarterMetric):
        seed = [
            ("EU", "Q1", "web", 10.0),
            ("EU", "Q1", "app", 20.0),
            ("EU", "Q1", "store", 5.0),
            ("EU", "Q2", "web", 15.0),
            ("EU", "Q2", "app", 25.0),
            ("EU", "Q2", "store", 10.0),
            ("US", "Q1", "web", 30.0),
            ("US", "Q1", "app", 40.0),
            ("US", "Q1", "store", 10.0),
            ("US", "Q2", "web", 35.0),
            ("US", "Q2", "app", 45.0),
            ("US", "Q2", "store", 20.0),
        ]
        for region, quarter, channel, amount in seed:
            await QuarterMetric(
                region=region,
                quarter=quarter,
                channel=channel,
                amount=amount,
            ).insert()

        base = QuarterMetric.find().frame()
        (faceted,) = await base.facet(
            by_region=lambda f: (
                f.group_by("region")
                .agg(total=agg.Sum(QuarterMetric.amount))
                .sort("region")
            ),
            by_channel=lambda f: (
                f.group_by("channel")
                .agg(total=agg.Sum(QuarterMetric.amount))
                .sort("channel")
            ),
        ).to_list()
        assert faceted["by_region"] == [
            {"region": "EU", "total": 85.0},
            {"region": "US", "total": 180.0},
        ]
        assert faceted["by_channel"] == [
            {"channel": "app", "total": 130.0},
            {"channel": "store", "total": 45.0},
            {"channel": "web", "total": 90.0},
        ]

        pivoted_frame = base.pivot(
            index="region",
            on="quarter",
            value=agg.Sum(QuarterMetric.amount),
        ).sort("region")
        wide = await pivoted_frame.to_list()
        assert wide == [
            {"region": "EU", "Q1": 35.0, "Q2": 50.0},
            {"region": "US", "Q1": 80.0, "Q2": 100.0},
        ]

        long_rows = (
            await pivoted_frame.unpivot(
                ["Q1", "Q2"],
                index=["region"],
                variable_name="quarter",
                value_name="amount",
            )
            .sort("region", "quarter")
            .to_list()
        )
        assert long_rows == [
            {"region": "EU", "quarter": "Q1", "amount": 35.0},
            {"region": "EU", "quarter": "Q2", "amount": 50.0},
            {"region": "US", "quarter": "Q1", "amount": 80.0},
            {"region": "US", "quarter": "Q2", "amount": 100.0},
        ]

        heatmap = charts.heatmap(
            long_rows, x="quarter", y="region", value="amount"
        )
        _assert_valid_svg(heatmap.svg())
        assert '<figure class="bc"' in heatmap.html()

        multiples = charts.multiples(
            long_rows, x="quarter", y="amount", by="region"
        )
        _assert_valid_svg(multiples.svg())
        assert '<figure class="bc"' in multiples.html()
