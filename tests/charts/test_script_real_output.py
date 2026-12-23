"""The real output of `beanie.charts` against the browser script.

The figures are written to a folder, `tests/charts/js/real.test.js` loads each
of them in jsdom with the scripts: the script must start, hiding and showing a
series must give back the drawing of the Python side (so both agree on the axis
rule, the number of decimals and the shapes), and the first tooltip must have
text.
"""

from __future__ import annotations

import datetime as dt
import os
import subprocess
from pathlib import Path

import pytest

from beanie import charts
from beanie.charts import ChartKind
from tests.charts.helpers import require_jsdom
from tests.support.process import REPOSITORY

pytestmark = pytest.mark.feature

DAYS = [
    {
        "day": dt.date(2026, 10, 1) + dt.timedelta(days=i),
        "revenue": 100.0 + i * 7 + (i % 5) * 13,
        "orders": 50.0 + i * 3,
        "channel": "web" if i % 2 else "shop",
    }
    for i in range(20)
]
ZONES = [
    {"zone": f"zone-{i}", "servers": 10 + i * 4, "cost": 100 - i * 6}
    for i in range(8)
]
POINTS = [
    {
        "price": 5 + i * 3,
        "units": 200 - i * 9 + (i % 3) * 20,
        "kind": "a" if i % 2 else "b",
    }
    for i in range(12)
]
CELLS = [
    {"cohort": f"c{i}", "month": m, "retention": 100 - m * 9 - i * 3}
    for i in range(5)
    for m in range(6)
]
FUNNEL = [
    {"step": "Visited", "users": 1000},
    {"step": "Signed up", "users": 400},
    {"step": "Paid", "users": 100},
]
PANELS = [
    {
        "customer": customer,
        "day": dt.date(2026, 10, 1) + dt.timedelta(days=i),
        "revenue": 50.0 * (c + 1) + i * (c + 2),
        "orders": 5.0 * (c + 1) + i,
    }
    for c, customer in enumerate(["Acme", "Birch", "Cedar"])
    for i in range(8)
]
NEGATIVE = [{"zone": f"z{i}", "a": -9.0 + i, "b": -3.0 - i} for i in range(5)]
MIXED = [{"zone": f"z{i}", "a": 8.0 - 3 * i, "b": -4.0 - i} for i in range(5)]
NEGATIVE_DAYS = [
    {
        "day": dt.date(2026, 10, 1) + dt.timedelta(days=i),
        "a": -9.0 + i,
        "b": -2.0 - i,
    }
    for i in range(6)
]
NEGATIVE_PANELS = [
    {
        "customer": c,
        "day": dt.date(2026, 10, 1) + dt.timedelta(days=i),
        "a": -9.0 + i - k,
        "b": -2.0 - i,
    }
    for k, c in enumerate(["A", "B"])
    for i in range(5)
]
CASES = {
    "line": lambda: charts.line(
        DAYS, "day", ["revenue", "orders"], title="Daily"
    ),
    "line-one": lambda: charts.line(DAYS, "day", "revenue", title="One"),
    "line-color": lambda: charts.line(DAYS, "day", "revenue", color="channel"),
    "area": lambda: charts.area(
        DAYS, "day", ["revenue", "orders"], title="Area"
    ),
    "area-stack": lambda: charts.area(
        DAYS, "day", ["revenue", "orders"], stack=True
    ),
    "area-percent": lambda: charts.area(
        DAYS, "day", ["revenue", "orders"], stack="percent"
    ),
    "bubble": lambda: charts.scatter(
        POINTS, "price", "units", color="kind", size="units"
    ),
    "bar": lambda: charts.bar(ZONES, "zone", "servers", title="Servers"),
    "bar-group": lambda: charts.bar(ZONES, "zone", ["servers", "cost"]),
    "bar-stack": lambda: charts.bar(
        ZONES, "zone", ["servers", "cost"], stack=True
    ),
    "bar-percent": lambda: charts.bar(
        ZONES, "zone", ["servers", "cost"], stack="percent"
    ),
    "barh": lambda: charts.barh(ZONES, "zone", "servers"),
    "histogram": lambda: charts.histogram(ZONES, "servers", bins=5),
    "scatter": lambda: charts.scatter(POINTS, "price", "units", color="kind"),
    "funnel": lambda: charts.funnel(FUNNEL, "step", "users", title="Funnel"),
    "multiples": lambda: charts.multiples(
        PANELS, "day", ["revenue", "orders"], by="customer"
    ),
    "multiples-area": lambda: charts.multiples(
        PANELS, "day", "revenue", by="customer", kind=ChartKind.AREA
    ),
    "multiples-bar": lambda: charts.multiples(
        PANELS, "day", "revenue", by="customer", kind=ChartKind.BAR
    ),
    "bar-negative": lambda: charts.bar(
        NEGATIVE, "zone", ["a", "b"], title="All below zero"
    ),
    "bar-mixed": lambda: charts.bar(MIXED, "zone", ["a", "b"]),
    "barh-negative": lambda: charts.barh(NEGATIVE, "zone", ["a", "b"]),
    "line-negative": lambda: charts.line(NEGATIVE_DAYS, "day", ["a", "b"]),
    "area-negative": lambda: charts.area(NEGATIVE_DAYS, "day", ["a", "b"]),
    "multiples-bar-negative": lambda: charts.multiples(
        NEGATIVE_PANELS, "day", ["a", "b"], by="customer", kind=ChartKind.BAR
    ),
    "heatmap": lambda: charts.heatmap(CELLS, "month", "cohort", "retention"),
}


def test_the_script_accepts_the_real_output(tmp_path: Path):
    node, _ = require_jsdom()
    made = []
    for name, build in CASES.items():
        html = build().html()
        (tmp_path / f"{name}.html").write_text(html, encoding="utf-8")
        made.append(name)
    assert {"line", "area"} <= set(made)
    env = dict(os.environ, BEANIE_REAL_PAGES=str(tmp_path))
    done = subprocess.run(
        [node, "--test", "tests/charts/js/real.test.js"],
        cwd=REPOSITORY,
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert done.returncode == 0, done.stdout[-6000:] + done.stderr[-2000:]
