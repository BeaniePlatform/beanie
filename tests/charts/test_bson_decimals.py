"""BEANI-2342: the one chart engine reads Decimal128, the type that query
results and Frame rows hold for money. Every case calls the real engine and
compares with the same data as plain floats."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

import pytest
from bson.decimal128 import Decimal128

from beanie import charts
from beanie.charts import _data as data_
from beanie.exceptions import ChartError
from tests.charts.helpers import classes, parse_spec, parse_xml

pytestmark = pytest.mark.unit


def money(text: str) -> Decimal128:
    return Decimal128(Decimal(text))


def test_decimal128_values_are_numbers() -> None:
    assert data_.numbers([money("12.5"), money("-3"), None], "total") == [
        12.5,
        -3.0,
        None,
    ]


def test_a_decimal128_nan_is_a_gap_like_any_nan():
    assert data_.numbers([money("NaN"), money("1")], "total") == [None, 1.0]


def test_a_decimal128_infinity_is_refused_with_a_hint():
    with pytest.raises(ChartError, match="infinity") as caught:
        data_.numbers([money("Infinity")], "total")
    assert caught.value.beanie_hint


@pytest.mark.parametrize("text", ["1E+20", "-1E+16", "1E-7"])
def test_a_decimal128_beyond_the_range_is_refused_like_a_float(text):
    with pytest.raises(ChartError, match="scale the data first"):
        data_.numbers([money(text)], "total")


def test_a_bar_chart_of_decimal128_is_the_chart_of_the_floats():
    names = ["paid", "open", "late"]
    plain = [10.5, 7.25, 3.0]
    as_decimal = [
        {"s": n, "t": money(str(v))} for n, v in zip(names, plain, strict=True)
    ]
    as_float = [{"s": n, "t": v} for n, v in zip(names, plain, strict=True)]
    got = charts.bar(as_decimal, "s", "t")
    assert got.html(id="a") == charts.bar(as_float, "s", "t").html(id="a")
    assert "10.5" in got.html()


def test_a_decimal128_x_is_a_number_axis_and_is_sorted():
    values = [3, 1, 2]
    rows = [{"x": money(str(v)), "y": float(v)} for v in values]
    plain = [{"x": float(v), "y": float(v)} for v in values]
    got = charts.line(rows, "x", "y")
    assert got.html(id="a") == charts.line(plain, "x", "y").html(id="a")


def test_a_histogram_of_decimal128_is_the_histogram_of_the_floats():
    values = ["1", "2", "2", "9.5"]
    got = charts.hist([{"v": money(v)} for v in values], "v", bins=3)
    plain = charts.hist([{"v": float(v)} for v in values], "v", bins=3)
    assert got.html(id="a") == plain.html(id="a")


def test_decimal128_in_a_series_with_a_color_column():
    rows = [
        {"d": dt.date(2026, 1, 1 + i), "g": g, "v": money(str(i + 1))}
        for i in range(3)
        for g in ("a", "b")
    ]
    plain = [{**r, "v": float(r["v"].to_decimal())} for r in rows]
    got = charts.bar(rows, "d", "v", color="g")
    assert got.html(id="a") == charts.bar(plain, "d", "v", color="g").html(
        id="a"
    )


def test_reference_accepts_decimal_and_decimal128_across_chart_kinds():
    rows = [{"a": "x", "v": Decimal("10")}, {"a": "y", "v": Decimal("20")}]
    plain = [{"a": "x", "v": 10.0}, {"a": "y", "v": 20.0}]
    for builder in (charts.bar, charts.barh, charts.line, charts.area):
        for ref_val, expected_float in (
            (Decimal("15"), 15.0),
            (Decimal128("15"), 15.0),
        ):
            got = builder(rows, x="a", y="v", reference=ref_val)
            expected = builder(plain, x="a", y="v", reference=expected_float)
            assert got.html(id="a") == expected.html(id="a")
            assert parse_spec(got.html())["refs"] == [expected_float]

        got_list = builder(
            rows,
            x="a",
            y="v",
            reference=[Decimal("12.5"), Decimal128("18")],
        )
        expected_list = builder(plain, x="a", y="v", reference=[12.5, 18.0])
        assert got_list.html(id="a") == expected_list.html(id="a")
        assert parse_spec(got_list.html())["refs"] == [12.5, 18.0]

    hist_rows = [{"v": money(v)} for v in ("1", "2", "2", "9.5")]
    hist_plain = [{"v": float(v)} for v in ("1", "2", "2", "9.5")]
    for ref_val in (Decimal("1"), Decimal128("1")):
        got_hist = charts.hist(hist_rows, "v", bins=3, reference=ref_val)
        expected_hist = charts.hist(hist_plain, "v", bins=3, reference=1.0)
        assert got_hist.html(id="a") == expected_hist.html(id="a")


@pytest.mark.parametrize(
    "bad",
    [
        Decimal("NaN"),
        Decimal("Infinity"),
        Decimal("-Infinity"),
        Decimal("sNaN"),
        Decimal("1e999"),
        Decimal128("NaN"),
        Decimal128("Infinity"),
        [Decimal("10"), Decimal("sNaN")],
        [Decimal("10"), Decimal("1e999")],
        [Decimal("10"), Decimal("Infinity")],
        [Decimal("10"), Decimal128("NaN")],
        [Decimal("10"), Decimal128("Infinity")],
    ],
)
def test_reference_refuses_non_finite_decimal_values_with_hint(bad):
    rows = [{"a": "x", "v": 10.0}, {"a": "y", "v": 20.0}]
    with pytest.raises(ChartError, match="finite") as caught:
        charts.bar(rows, x="a", y="v", reference=bad)
    assert caught.value.beanie_hint


@pytest.mark.parametrize("bad", [object(), dt.date(2026, 1, 1), "", b""])
def test_reference_refuses_non_iterable_with_chart_error_and_hint(bad):
    rows = [{"a": "x", "v": 10.0}, {"a": "y", "v": 20.0}]
    with pytest.raises(
        ChartError, match="reference is a number or a list of numbers"
    ) as caught:
        charts.bar(rows, x="a", y="v", reference=bad)
    assert caught.value.beanie_hint


@pytest.mark.parametrize("builder", [charts.line, charts.area])
def test_highlight_accepts_decimal_and_decimal128_on_numeric_axis(builder):
    rows = [
        {"x": Decimal("1"), "y": 10},
        {"x": Decimal("2"), "y": 20},
        {"x": Decimal("3"), "y": 15},
    ]
    plain = [
        {"x": 1.0, "y": 10.0},
        {"x": 2.0, "y": 20.0},
        {"x": 3.0, "y": 15.0},
    ]
    expected_svg = builder(plain, x="x", y="y", highlight=(1.0, 2.0)).svg()
    for pair in (
        (Decimal("1"), Decimal("2")),
        (Decimal128("1"), Decimal128("2")),
        (Decimal("1"), Decimal128("2")),
    ):
        svg = builder(rows, x="x", y="y", highlight=pair).svg()
        assert svg == expected_svg
        band = classes(parse_xml(svg), "bc-hl")[0]
        assert float(band.get("width") or "0") > 0


@pytest.mark.parametrize("builder", [charts.line, charts.area])
@pytest.mark.parametrize(
    "bad_pair",
    [
        (Decimal("NaN"), Decimal("2")),
        (Decimal("1"), Decimal("NaN")),
        (Decimal("Infinity"), Decimal("2")),
        (Decimal("-Infinity"), Decimal("2")),
        (Decimal("sNaN"), Decimal("2")),
        (Decimal("1e999"), Decimal("2")),
        (Decimal128("NaN"), Decimal128("2")),
        (Decimal("1"), Decimal128("Infinity")),
    ],
)
def test_highlight_refuses_non_finite_values_on_numeric_axis(
    builder, bad_pair
):
    rows = [{"x": Decimal("1"), "y": 10}, {"x": Decimal("2"), "y": 20}]
    with pytest.raises(ChartError, match="finite") as caught:
        builder(rows, x="x", y="y", highlight=bad_pair)
    assert caught.value.beanie_hint
