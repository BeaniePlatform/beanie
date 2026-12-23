"""Unit tests for how the edit form reads typed values, line endings and 64 bit integers."""

from __future__ import annotations

import datetime as dt
from typing import Any

import pytest
from bson import Decimal128, Int64

from beanie.platform.admin._editing import (
    Changes,
    fields_for_edit,
    parse_changes,
)

pytestmark = pytest.mark.unit

TYPED = {
    "_id": 1,
    "price": 1.5,
    "stock": 5,
    "views": Int64(5),
    "total": Decimal128("12.50"),
    "shipped": dt.datetime(2026, 11, 13, 9, 41, 7, tzinfo=dt.UTC),
    "title": "a",
}


def _submitted(document: dict[str, Any], **fields: str) -> dict[str, str]:
    """The form a browser sends back: every row as shown, then what was typed."""
    form = {f"f_{row.name}": row.value for row in fields_for_edit(document)}
    form.update({f"f_{name}": text for name, text in fields.items()})
    return form


def _read(document: dict[str, Any], **fields: str) -> Changes:
    return parse_changes(document, _submitted(document, **fields))


# ---------------------------------------------------------------- BEANI-775


def test_a_text_that_is_not_a_number_says_so_for_a_double() -> None:
    changes = _read(TYPED, price="abc")
    assert changes.set == {}
    assert changes.errors == ["price: not a valid number"]


@pytest.mark.parametrize("name", ["stock", "views"])
def test_an_integer_text_python_refuses_for_its_size_is_not_a_number(
    name: str,
) -> None:
    # the error of Python here has no "invalid literal" in it
    changes = _read(TYPED, **{name: "9" * 5000})
    assert changes.set == {}
    [error] = changes.errors
    assert error.startswith(f"{name}:")
    assert "Exceeds" not in error


def test_a_decimal_beyond_the_range_is_not_a_number() -> None:
    changes = _read(TYPED, total="1e99999")
    assert changes.set == {}
    assert changes.errors == ["total: not a valid number"]


def test_a_decimal_that_is_not_a_number_says_so() -> None:
    changes = _read(TYPED, total="abc")
    assert changes.errors == ["total: not a valid number"]


def test_a_bad_date_is_not_called_a_bad_number() -> None:
    changes = _read(TYPED, shipped="yesterday")
    assert changes.set == {}
    [error] = changes.errors
    assert error.startswith("shipped:")
    assert "not a valid number" not in error


# --------------------------------------------------------------- BEANI-1435


@pytest.mark.parametrize("name", ["stock", "views"])
@pytest.mark.parametrize("text", ["1_000", " \u0663 "])
def test_an_integer_field_takes_digits_with_an_optional_minus_only(
    name: str, text: str
) -> None:
    changes = _read(TYPED, **{name: text})
    assert changes.set == {}
    assert len(changes.errors) == 1
    assert changes.errors[0].startswith(f"{name}:")


@pytest.mark.parametrize("text", ["nan", "inf", "-inf", "1_0.5"])
def test_a_double_field_refuses_what_is_not_a_plain_number(text: str) -> None:
    changes = _read(TYPED, price=text)
    assert changes.set == {}
    assert len(changes.errors) == 1
    assert changes.errors[0].startswith("price:")


@pytest.mark.parametrize("name", ["stock", "views"])
@pytest.mark.parametrize("number", [2**63, 2**70, -(2**63) - 1])
def test_a_number_beyond_64_bits_is_refused_while_the_form_is_read(
    name: str, number: int
) -> None:
    changes = _read(TYPED, **{name: str(number)})
    assert changes.set == {}
    assert len(changes.errors) == 1
    assert changes.errors[0].startswith(f"{name}:")
    assert "64" in changes.errors[0]
    # the range is told by the hint of the error
    assert (
        "from -9223372036854775808 to 9223372036854775807" in changes.errors[0]
    )


@pytest.mark.parametrize("number", [2**63 - 1, -(2**63), -5])
def test_the_ends_of_the_64_bit_range_are_still_accepted(number: int) -> None:
    changes = _read(TYPED, views=str(number), stock=str(number))
    assert changes.errors == []
    assert changes.set == {"views": Int64(number), "stock": number}


@pytest.mark.parametrize(
    "text, number", [("2.5", 2.5), ("-2.5", -2.5), ("1e5", 100000.0)]
)
def test_a_double_field_takes_plain_numbers(text: str, number: float) -> None:
    changes = _read(TYPED, price=text)
    assert changes.errors == []
    assert changes.set == {"price": number}


def test_a_date_without_milliseconds_or_zone_is_saved_as_utc() -> None:
    changes = _read(TYPED, shipped="2026-12-01 10:00:00")
    assert changes.errors == []
    assert changes.set == {
        "shipped": dt.datetime(2026, 12, 1, 10, 0, tzinfo=dt.UTC)
    }


def test_a_date_that_cannot_be_read_names_the_format_to_write() -> None:
    changes = _read(TYPED, shipped="yesterday")
    [error] = changes.errors
    assert "YYYY-MM-DD" in error


# --------------------------------------------------------------- BEANI-1430


def test_a_text_with_a_lone_carriage_return_gets_a_textarea() -> None:
    [row] = [
        row
        for row in fields_for_edit({"_id": 1, "note": "a\rb"})
        if row.name == "note"
    ]
    assert row.widget == "textarea"


@pytest.mark.parametrize("ending", ["\r\n", "\r"])
def test_saving_another_field_leaves_a_text_with_other_line_endings_alone(
    ending: str,
) -> None:
    document = {"_id": 1, "title": "a", "note": f"line1{ending}line2"}
    # a browser sends every line ending of a textarea as CRLF
    changes = _read(document, title="b", note="line1\r\nline2")
    assert changes.errors == []
    assert changes.set == {"title": "b"}


def test_an_untouched_text_is_not_a_change_even_when_it_has_crlf() -> None:
    document = {"_id": 1, "note": "line1\r\nline2"}
    changes = _read(document, note="line1\r\nline2")
    assert changes.empty()


def test_a_real_edit_of_a_crlf_text_is_stored_with_newlines() -> None:
    document = {"_id": 1, "note": "line1\r\nline2"}
    changes = _read(document, note="line1\r\nline2\r\nline3")
    assert changes.set == {"note": "line1\nline2\nline3"}


# --------------------------------------------------------------- BEANI-1432


def test_a_small_long_inside_a_json_field_stays_a_long() -> None:
    document = {"_id": 1, "stats": {"views": Int64(7), "owner": "ann"}}
    form = _submitted(document)
    form["f_stats"] = form["f_stats"].replace('"ann"', '"bob"')
    changes = parse_changes(document, form)
    assert changes.errors == []
    stats = changes.set["stats"]
    assert stats["owner"] == "bob"
    assert type(stats["views"]) is Int64
    assert stats["views"] == 7


def test_a_json_field_shows_dates_with_their_type() -> None:
    document = {
        "_id": 1,
        "meta": {"at": dt.datetime(2026, 1, 2, tzinfo=dt.UTC)},
    }
    [row] = [r for r in fields_for_edit(document) if r.name == "meta"]
    assert "$date" in row.value


@pytest.mark.parametrize("length, widget", [(80, "text"), (81, "textarea")])
def test_a_long_one_line_text_gets_a_textarea_after_80_characters(
    length: int, widget: str
) -> None:
    [row] = [
        r
        for r in fields_for_edit({"_id": 1, "note": "x" * length})
        if r.name == "note"
    ]
    assert row.widget == widget


def test_a_double_that_overflows_is_not_a_number() -> None:
    changes = _read(TYPED, price="1e999")
    assert changes.set == {}
    assert changes.errors == ["price: not a valid number"]


def test_a_date_with_milliseconds_round_trips_and_can_lose_them() -> None:
    document = {
        "_id": 1,
        "shipped": dt.datetime(2026, 11, 13, 9, 41, 7, 123000),
    }
    [row] = [r for r in fields_for_edit(document) if r.name == "shipped"]
    assert row.value == "2026-11-13 09:41:07.123"
    assert _read(document).empty()
    changes = _read(document, shipped="2026-11-13 09:41:07")
    assert changes.set == {"shipped": dt.datetime(2026, 11, 13, 9, 41, 7)}
    assert changes.set["shipped"].tzinfo is None
