"""The charts the zoom tests of `tests/charts/js/zoom.test.js` run against (real output)."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

from beanie import charts

DAYS = [
    {
        "day": dt.date(2026, 10, 1) + dt.timedelta(days=i),
        "revenue": 100.0 + i * 7 + (i % 5) * 13,
        "orders": 50.0 + i * 3,
    }
    for i in range(24)
]
ZONES = [
    {"zone": f"zone-{i}", "servers": 10 + i * 4, "cost": 100 - i * 6}
    for i in range(9)
]
POINTS = [
    {
        "price": 5 + (i * 37) % 100,
        "units": 20 + (i * 53) % 180,
        "kind": "a" if i % 3 else "b",
        "weight": 1 + i % 7,
    }
    for i in range(80)
]
PANELS = [
    {
        "customer": c,
        "day": dt.date(2026, 10, 1) + dt.timedelta(days=i),
        "revenue": 50.0 + i * 2,
    }
    for c in ("Acme", "Birch")
    for i in range(8)
]
CELLS = [
    {"cohort": f"c{i}", "month": m, "retention": 100 - m * 9 - i * 3}
    for i in range(4)
    for m in range(5)
]
FUNNEL = [
    {"step": "Visited", "users": 1000},
    {"step": "Signed up", "users": 400},
    {"step": "Paid", "users": 100},
]

# name -> (chart builder, html arguments)
CASES = {
    "line": (lambda: charts.line(DAYS, "day", ["revenue", "orders"]), {}),
    "line-one": (lambda: charts.line(DAYS, "day", "revenue"), {}),
    "line-nozoom": (
        lambda: charts.line(DAYS, "day", "revenue"),
        {"zoom": False},
    ),
    "line-noexport": (
        lambda: charts.line(DAYS, "day", "revenue"),
        {"export": False},
    ),
    "line-highlight": (
        lambda: charts.line(
            DAYS,
            "day",
            "revenue",
            highlight=(DAYS[6]["day"], DAYS[9]["day"]),
        ),
        {},
    ),
    "area": (lambda: charts.area(DAYS, "day", ["revenue", "orders"]), {}),
    "area-stack": (
        lambda: charts.area(DAYS, "day", ["revenue", "orders"], stack=True),
        {},
    ),
    "area-percent": (
        lambda: charts.area(
            DAYS, "day", ["revenue", "orders"], stack="percent"
        ),
        {},
    ),
    "bar": (lambda: charts.bar(ZONES, "zone", "servers"), {}),
    "bar-group": (lambda: charts.bar(ZONES, "zone", ["servers", "cost"]), {}),
    "bar-stack": (
        lambda: charts.bar(ZONES, "zone", ["servers", "cost"], stack=True),
        {},
    ),
    "barh": (lambda: charts.barh(ZONES, "zone", "servers"), {}),
    "histogram": (lambda: charts.histogram(ZONES, "servers", bins=8), {}),
    "scatter": (
        lambda: charts.scatter(POINTS, "price", "units", color="kind"),
        {},
    ),
    "scatter-nozoom": (
        lambda: charts.scatter(POINTS, "price", "units", color="kind"),
        {"zoom": False},
    ),
    "bubble": (
        lambda: charts.scatter(
            POINTS, "price", "units", color="kind", size="weight"
        ),
        {},
    ),
    "heatmap": (
        lambda: charts.heatmap(CELLS, "month", "cohort", "retention"),
        {},
    ),
    "funnel": (lambda: charts.funnel(FUNNEL, "step", "users"), {}),
    "multiples": (
        lambda: charts.multiples(PANELS, "day", "revenue", by="customer"),
        {},
    ),
}


def write_pages(folder: Path) -> None:
    for name, (build, arguments) in CASES.items():
        (folder / f"{name}.html").write_text(
            build().html(**arguments), encoding="utf-8"
        )
