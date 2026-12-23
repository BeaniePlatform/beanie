"""Unit tests for chart data ingestion, number validation, x-axis kinds, and series folding."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal
from typing import Any

import pytest

from beanie import charts
from beanie.exceptions import ChartError
from tests.charts.helpers import parse_spec

pytestmark = pytest.mark.unit

ROWS = [
    {"day": "a", "n": 1, "m": 2.5},
    {"day": "b", "n": 3},
    {"day": "c", "n": None, "m": 4},
]


def test_columns_from_a_list_of_dicts_fill_missing_keys_with_none():
    spec = parse_spec(charts.bar(ROWS, "day", ["n", "m"]).html())
    assert spec["x"]["labels"] == ["a", "b", "c"]
    assert spec["series"][0]["values"] == [1.0, 3.0, None]
    assert spec["series"][1]["values"] == [2.5, None, 4.0]


def test_columns_from_a_list_of_dicts_with_non_string_keys():
    spec = parse_spec(
        charts.bar([{1: "x", 2: 10}, {"1": "y", "2": 20}], "1", "2").html()
    )
    assert spec["x"]["labels"] == ["x", "y"]
    assert spec["series"][0]["values"] == [10.0, 20.0]


def test_columns_from_a_dict_of_lists():
    spec = parse_spec(
        charts.bar({"a": ("u", "v"), "b": [3, 4]}, "a", "b").html()
    )
    assert spec["x"]["labels"] == ["u", "v"]
    assert spec["series"][0]["values"] == [3.0, 4.0]


def test_columns_of_different_lengths_are_an_error():
    with pytest.raises(ChartError, match="different lengths") as exc:
        charts.bar({"a": ["u", "v"], "b": [3]}, "a", "b")
    assert exc.value.beanie_hint


def test_columns_from_pandas_polars_and_arrow():
    pandas = pytest.importorskip("pandas")
    polars = pytest.importorskip("polars")
    pyarrow = pytest.importorskip("pyarrow")
    raw = {"k": ["a", "b"], "v": [1.5, 2.5]}
    for table in (
        pandas.DataFrame(raw),
        polars.DataFrame(raw),
        pyarrow.table(raw),
    ):
        spec = parse_spec(charts.bar(table, "k", "v").html())
        assert spec["x"]["labels"] == ["a", "b"]
        assert spec["series"][0]["values"] == [1.5, 2.5]


@pytest.mark.parametrize("data", [42, "text", b"bytes", None, object()])
def test_other_things_are_not_data(data):
    with pytest.raises(ChartError, match="list of dicts") as exc:
        charts.bar(data, "k", "v")
    assert exc.value.beanie_hint


def test_a_row_that_is_not_a_dict_is_an_error():
    with pytest.raises(ChartError, match="must be a dict") as exc:
        charts.bar([{"k": "a", "v": 1}, (1, 2)], "k", "v")
    assert exc.value.beanie_hint


@pytest.mark.parametrize(
    "bad",
    [
        {"x": 5, "y": [1]},
        {"x": "abc", "y": [1, 2, 3]},
        {"x": b"ab", "y": [1]},
    ],
)
def test_a_column_that_is_not_a_list_is_a_chart_error_with_its_name(bad):
    with pytest.raises(ChartError, match="column 'x' is not a list") as exc:
        charts.bar(bad, "x", "y")
    assert exc.value.beanie_hint


def test_column_names_the_missing_column():
    columns = {"a": ["u"], "b": [2]}
    assert parse_spec(charts.bar(columns, "a", "b").html())["series"][0][
        "values"
    ] == [2.0]
    with pytest.raises(
        ChartError, match=r"'zzz' is not in the data.*a, b"
    ) as exc:
        charts.bar(columns, "a", "zzz")
    assert exc.value.beanie_hint


def test_numbers_convert_and_leave_gaps():
    data = {
        "k": ["a", "b", "c", "d", "e"],
        "y": [1, 2.5, Decimal("3.5"), None, float("nan")],
    }
    spec = parse_spec(charts.bar(data, "k", "y").html())
    assert spec["series"][0]["values"] == [1.0, 2.5, 3.5, None, None]


def test_numbers_accept_numpy_like_scalars():
    numpy = pytest.importorskip("numpy")
    data = {"k": ["a", "b"], "y": [numpy.int64(2), numpy.float32(1.5)]}
    spec = parse_spec(charts.bar(data, "k", "y").html())
    assert spec["series"][0]["values"] == [2.0, 1.5]


@pytest.mark.parametrize("bad", ["12", b"1", True, dt.date(2026, 1, 1), [1]])
def test_numbers_refuse_what_is_not_a_number(bad):
    with pytest.raises(ChartError, match="needs numbers") as exc:
        charts.bar({"k": ["a", "b"], "y": [1, bad]}, "k", "y")
    assert exc.value.beanie_hint


def test_numbers_refuse_an_infinity():
    with pytest.raises(ChartError, match="infinity") as exc:
        charts.bar({"k": ["a"], "y": [float("inf")]}, "k", "y")
    assert exc.value.beanie_hint


def test_a_signaling_nan_is_a_chart_error():
    with pytest.raises(ChartError, match="needs numbers") as exc:
        charts.bar({"k": ["a"], "y": [Decimal("sNaN")]}, "k", "y")
    assert exc.value.beanie_hint


@pytest.mark.parametrize("big", [1e16, -1e308, 1.7976931348623157e308])
def test_numbers_refuse_a_number_the_axis_cannot_hold(big):
    with pytest.raises(ChartError, match="scale the data") as exc:
        charts.bar({"k": ["a"], "y": [big]}, "k", "y")
    assert exc.value.beanie_hint


def test_numbers_accept_the_largest_allowed_number():
    spec = parse_spec(
        charts.bar({"k": ["a", "b"], "y": [1e15, -1e15]}, "k", "y").html()
    )
    assert spec["series"][0]["values"] == [1e15, -1e15]


@pytest.mark.parametrize("small", [1.2e-7, -3e-9, 9.9e-7])
def test_numbers_refuse_a_number_the_labels_cannot_show(small):
    with pytest.raises(ChartError, match="scale the data first") as exc:
        charts.bar({"k": ["a"], "y": [small]}, "k", "y")
    assert exc.value.beanie_hint


def test_numbers_accept_small_numbers_and_zero():
    spec = parse_spec(
        charts.bar(
            {"k": ["a", "b", "c", "d"], "y": [1e-6, 0, -0.0, 2e-5]}, "k", "y"
        ).html()
    )
    assert spec["series"][0]["values"] == [1e-6, 0.0, 0.0, 2e-5]


def test_a_huge_whole_number_is_an_error_not_an_overflow():
    with pytest.raises(ChartError, match="scale the data first") as exc_pos:
        charts.bar({"k": ["a"], "y": [10**400]}, "k", "y")
    assert exc_pos.value.beanie_hint
    with pytest.raises(ChartError, match="scale the data first") as exc_neg:
        charts.bar({"k": ["a"], "y": [-(10**400)]}, "k", "y")
    assert exc_neg.value.beanie_hint


@pytest.mark.parametrize(
    "xs,expected",
    [
        ([dt.date(2026, 1, 1), dt.datetime(2026, 1, 2)], "time"),
        ([1, 2.5], "number"),
        (["a", "b"], "category"),
        ([1, "b"], "category"),
        ([True, False], "category"),
    ],
)
def test_x_kind_detection(xs, expected):
    spec = parse_spec(charts.line({"x": xs, "y": [1, 2]}, "x", "y").html())
    assert spec["x"]["kind"] == expected


def test_x_with_a_missing_value_is_an_error():
    with pytest.raises(ChartError, match="missing value") as exc:
        charts.line({"x": [1, None], "y": [1, 2]}, "x", "y")
    assert exc.value.beanie_hint


def test_timestamps_and_time_labels_for_dates_and_datetimes():
    aware = dt.datetime(
        1970, 1, 1, 3, 0, tzinfo=dt.timezone(dt.timedelta(hours=2))
    )
    naive = dt.datetime(1970, 1, 1, 1, 0)
    date_val = dt.date(1970, 1, 2)
    spec_naive = parse_spec(
        charts.line({"x": [naive, date_val], "y": [1, 2]}, "x", "y").html()
    )
    spec_aware = parse_spec(
        charts.line({"x": [aware, date_val], "y": [1, 2]}, "x", "y").html()
    )
    assert spec_naive["x"]["kind"] == "time"
    # naive 01:00 UTC and aware 03:00+02:00 share the same UTC timestamp (3600s)
    assert spec_naive["x"]["px"] == pytest.approx(spec_aware["x"]["px"])
    assert spec_naive["x"]["px"][1] > spec_naive["x"]["px"][0]
    with pytest.raises(ChartError, match="same x value twice") as exc:
        charts.line({"x": [naive, aware], "y": [1, 2]}, "x", "y")
    assert exc.value.beanie_hint


def test_time_labels_short_and_long_in_english():
    days = [dt.date(2025, 10, 12), dt.date(2025, 11, 15)]
    spec = parse_spec(charts.line({"x": days, "y": [1, 2]}, "x", "y").html())
    assert spec["x"]["labels"] == ["12 Oct", "15 Nov"]
    assert spec["x"]["tips"] == ["Sun 12 Oct 2025", "Sat 15 Nov 2025"]


def test_time_labels_of_a_long_span_show_the_year():
    days = [dt.date(2024, 1, 1), dt.date(2026, 3, 1)]
    spec = parse_spec(charts.line({"x": days, "y": [1, 2]}, "x", "y").html())
    assert spec["x"]["labels"] == ["Jan 2024", "Mar 2026"]


def test_time_labels_with_a_clock():
    moments = [dt.datetime(2026, 1, 1, 9, 30), dt.datetime(2026, 1, 1, 18, 0)]
    spec = parse_spec(
        charts.line({"x": moments, "y": [1, 2]}, "x", "y").html()
    )
    assert spec["x"]["labels"] == ["01 Jan 09:30", "01 Jan 18:00"]
    assert spec["x"]["tips"][0] == "Thu 01 Jan 2026 09:30"


def test_time_labels_normalize_mixed_timezone_offsets_to_utc():
    tz_p5 = dt.timezone(dt.timedelta(hours=5))
    tz_m5 = dt.timezone(dt.timedelta(hours=-5))
    t_early = dt.datetime(2026, 3, 1, 10, 0, tzinfo=tz_p5)  # 05:00 UTC
    t_late = dt.datetime(2026, 3, 1, 1, 0, tzinfo=tz_m5)  # 06:00 UTC
    spec = parse_spec(
        charts.line(
            [{"ts": t_early, "v": 10}, {"ts": t_late, "v": 20}], x="ts", y="v"
        ).html()
    )
    assert spec["x"]["labels"] == ["01 Mar 05:00", "01 Mar 06:00"]
    assert spec["x"]["tips"] == [
        "Sun 01 Mar 2026 05:00",
        "Sun 01 Mar 2026 06:00",
    ]

    # Cross-day UTC rollover where local clock is midnight (00:00+05:00 -> 19:00 prev day UTC)
    t_midnight_local = dt.datetime(2026, 3, 1, 0, 0, tzinfo=tz_p5)
    t_midnight_utc = dt.datetime(2026, 3, 1, 5, 0, tzinfo=tz_p5)
    rollover = parse_spec(
        charts.line(
            [
                {"ts": t_midnight_local, "v": 1},
                {"ts": t_midnight_utc, "v": 2},
            ],
            x="ts",
            y="v",
        ).html()
    )
    assert rollover["x"]["labels"] == ["28 Feb 19:00", "01 Mar 00:00"]
    assert rollover["x"]["tips"] == [
        "Sat 28 Feb 2026 19:00",
        "Sun 01 Mar 2026 00:00",
    ]

    # Aware and equivalent naive UTC datetimes produce identical labels
    naive_spec = parse_spec(
        charts.line(
            [
                {"ts": dt.datetime(2026, 3, 1, 5, 0), "v": 10},
                {"ts": dt.datetime(2026, 3, 1, 6, 0), "v": 20},
            ],
            x="ts",
            y="v",
        ).html()
    )
    assert spec["x"]["labels"] == naive_spec["x"]["labels"]
    assert spec["x"]["tips"] == naive_spec["x"]["tips"]


def test_time_labels_with_time_flag_and_year_rollover_use_utc():
    tz_p5 = dt.timezone(dt.timedelta(hours=5))

    # All-midnight-local inputs (00:00+05:00 -> 19:00 UTC prev day) MUST show clock
    all_midnight_local = parse_spec(
        charts.line(
            [
                {"ts": dt.datetime(2026, 3, 1, 0, 0, tzinfo=tz_p5), "v": 1},
                {"ts": dt.datetime(2026, 3, 2, 0, 0, tzinfo=tz_p5), "v": 2},
            ],
            x="ts",
            y="v",
        ).html()
    )
    assert all_midnight_local["x"]["labels"] == [
        "28 Feb 19:00",
        "01 Mar 19:00",
    ]
    assert all_midnight_local["x"]["tips"] == [
        "Sat 28 Feb 2026 19:00",
        "Sun 01 Mar 2026 19:00",
    ]

    # All-midnight-UTC inputs (05:00+05:00 -> 00:00 UTC) MUST omit spurious 00:00 clock
    all_midnight_utc = parse_spec(
        charts.line(
            [
                {"ts": dt.datetime(2026, 3, 1, 5, 0, tzinfo=tz_p5), "v": 1},
                {"ts": dt.datetime(2026, 3, 2, 5, 0, tzinfo=tz_p5), "v": 2},
            ],
            x="ts",
            y="v",
        ).html()
    )
    assert all_midnight_utc["x"]["labels"] == ["01 Mar", "02 Mar"]
    assert all_midnight_utc["x"]["tips"] == [
        "Sun 01 Mar 2026",
        "Mon 02 Mar 2026",
    ]

    # span_days > 400 UTC year rollover (2026-01-01 02:00+05:00 -> 2025-12-31 21:00 UTC)
    long_span = parse_spec(
        charts.line(
            [
                {"ts": dt.datetime(2026, 1, 1, 2, 0, tzinfo=tz_p5), "v": 1},
                {"ts": dt.datetime(2027, 6, 1, 2, 0, tzinfo=tz_p5), "v": 2},
            ],
            x="ts",
            y="v",
        ).html()
    )
    assert long_span["x"]["labels"] == ["Dec 2025", "May 2027"]
    assert long_span["x"]["tips"] == [
        "Wed 31 Dec 2025 21:00",
        "Mon 31 May 2027 21:00",
    ]


# -- numeric x bounds and Other group folding -------------------------


@pytest.mark.parametrize(
    "x", [10**400, 1e300, float("inf")], ids=["huge-int", "1e300", "inf"]
)
def test_an_x_number_beyond_the_bound_is_a_chart_error_naming_the_column(x):
    rows = [{"x": 1, "y": 1}, {"x": x, "y": 2}]
    with pytest.raises(ChartError) as caught:
        charts.line(rows, "x", "y")
    assert "'x'" in str(caught.value)
    assert caught.value.beanie_hint


def test_a_nan_x_is_refused_not_kept_as_a_key():
    rows = [{"x": 1, "y": 1}, {"x": float("nan"), "y": 2}]
    with pytest.raises(ChartError, match="NaN") as caught:
        charts.line(rows, "x", "y")
    assert "'x'" in str(caught.value)
    assert caught.value.beanie_hint


def test_an_x_number_inside_the_bound_still_draws():
    rows = [{"x": 1, "y": 1}, {"x": 2.5e14, "y": 2}]
    assert "<svg" in charts.line(rows, "x", "y").svg()


def _groups(names, big):
    rows = []
    for i, name in enumerate(names):
        for day in (1, 2):
            rows.append(
                {
                    "day": day,
                    "g": name,
                    "v": 1000 + i if name == big else i + 1,
                }
            )
    return rows


def test_a_real_group_other_among_the_kept_ones_is_refused_with_a_hint():
    names = ["Other"] + [f"g{i}" for i in range(9)]
    with pytest.raises(ChartError) as caught:
        charts.line(_groups(names, "Other"), "day", "v", color="g")
    assert "Other" in str(caught.value)
    assert caught.value.beanie_hint


def test_a_real_group_other_that_is_folded_stays_inside_the_fold():
    names = ["Other"] + [f"g{i}" for i in range(9)]
    chart = charts.line(_groups(names, "g9"), "day", "v", color="g")
    series_names = [s["name"] for s in parse_spec(chart.html())["series"]]
    assert series_names.count("Other") == 1


def test_without_a_real_other_the_fold_is_still_called_other():
    names = [f"g{i}" for i in range(10)]
    chart = charts.line(_groups(names, "g9"), "day", "v", color="g")
    series_names = [s["name"] for s in parse_spec(chart.html())["series"]]
    assert series_names.count("Other") == 1


@pytest.mark.parametrize(
    "x_val,y_val,color_val",
    [
        (["a"], "b", None),
        (123, "b", None),
        ("a", 123, None),
        ("a", [["b"]], None),
        ("a", "b", ["c"]),
        ("a", "b", 123),
    ],
)
def test_non_string_column_names_raise_chart_error_with_hint(
    x_val, y_val, color_val
):
    with pytest.raises(ChartError) as caught:
        charts.bar([{"a": 1, "b": 2}], x=x_val, y=y_val, color=color_val)
    message = str(caught.value).lower()
    assert "column name" in message or "string" in message, caught.value
    assert "not in the data" not in message, caught.value
    assert caught.value.beanie_hint


def test_notebook_chart_non_string_x_or_y_raises_chart_error_with_hint():
    from beanie.notebook._kernel.chart import Chart as KernelChart

    chart = KernelChart()
    bad_x: Any = ["a"]
    with pytest.raises(ChartError) as caught_x:
        chart.bar([{"a": 1, "b": 2}], x=bad_x)
    assert (
        "column name" in str(caught_x.value).lower()
        or "string" in str(caught_x.value).lower()
    ), caught_x.value
    assert caught_x.value.beanie_hint

    bad_y: Any = 123
    with pytest.raises(ChartError) as caught_y:
        chart.bar([{"a": 1, "b": 2}], x="a", y=bad_y)
    assert (
        "column name" in str(caught_y.value).lower()
        or "string" in str(caught_y.value).lower()
    ), caught_y.value
    assert caught_y.value.beanie_hint

    chart.bar([{"a": "x", "b": 2}], x="a", y="b")
    chart.bar([{"a": "x", "b": 2}], x="a", y=["b"])
    assert len(chart.sink) == 2


def test_histogram_bins_with_infinite_span_raises_chart_error_with_hint():
    from beanie.charts._bars import histogram_bins

    with pytest.raises(ChartError) as caught:
        histogram_bins([-1e308, 1e308], 10)
    message = str(caught.value).lower()
    assert "finite" in message or "range" in message or "too large" in message
    assert caught.value.beanie_hint
