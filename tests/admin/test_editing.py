"""Unit tests for editing logic: widgets, change parsing, the write guard and the order of fieldsets."""

from __future__ import annotations

import datetime as dt
import json
import uuid
from typing import Any

import pytest
from bson import Binary, Decimal128, Int64, ObjectId

from beanie._codec.ejson import to_ejson
from beanie.exceptions import FormError
from beanie.platform.admin._common import is_shortened
from beanie.platform.admin._editing import (
    arranged,
    field_text,
    fields_for_edit,
    guard_filter,
    named_values,
    parse_changes,
    read_json,
)

pytestmark = pytest.mark.unit

OID = ObjectId("6554a1f0c3b2d4e5f6a7b8c9")
DOC: dict[str, Any] = {
    "_id": OID,
    "name": "Anna",
    "age": 30,
    "big": Int64(5),
    "score": 1.5,
    "price": Decimal128("214.00"),
    "active": True,
    "born": dt.datetime(2026, 11, 13, 9, 41, 7),
    "owner": ObjectId("6554a1f0c3b2d4e5f6a7b8ca"),
    "note": None,
    "address": {"city": "Rome"},
    "tags": ["a", "b"],
    "blob": Binary(b"abc"),
}


def _form(**fields: str) -> dict[str, str]:
    """Build a submitted form where unchanged rows are returned as shown."""
    rows = {f"f_{r.name}": r.value for r in fields_for_edit(DOC)}
    rows.update(fields)
    return rows


def test_each_field_gets_the_widget_of_its_type() -> None:
    widgets = {r.name: r.widget for r in fields_for_edit(DOC)}
    assert widgets["_id"] == "locked"
    assert widgets["name"] == "text"
    assert widgets["age"] == "text"
    assert widgets["active"] == "bool"
    assert widgets["note"] == "json"
    assert widgets["address"] == "json"
    assert widgets["tags"] == "json"
    assert widgets["blob"] == "locked"


def test_long_or_multiline_text_gets_a_text_area() -> None:
    wide = {"long_text": "x" * 200, "multi": "one\ntwo", "short": "short"}
    widgets = {r.name: r.widget for r in fields_for_edit(wide)}
    assert widgets == {
        "long_text": "textarea",
        "multi": "textarea",
        "short": "text",
    }


def test_values_have_a_text_the_user_can_read_and_edit() -> None:
    assert field_text(True) == "true"
    assert (
        field_text(dt.datetime(2026, 1, 2, 3, 4, 5)) == "2026-01-02 03:04:05"
    )
    assert field_text(Decimal128("1.50")) == "1.50"
    assert field_text({"city": "Rome"}).startswith("{")


def test_nothing_changed_means_no_changes() -> None:
    changes = parse_changes(DOC, _form())
    assert changes.empty()
    assert changes.errors == []


def test_a_changed_value_keeps_the_type_it_had() -> None:
    changes = parse_changes(
        DOC,
        _form(
            f_name="Anne",
            f_age="31",
            f_big="9",
            f_score="2.25",
            f_price="300.5",
            f_active="false",
            f_born="2026-12-01 10:00:00",
        ),
    )
    assert changes.errors == []
    assert changes.set["name"] == "Anne"
    assert changes.set["age"] == 31
    assert isinstance(changes.set["big"], Int64)
    assert changes.set["score"] == pytest.approx(2.25)
    assert isinstance(changes.set["price"], Decimal128)
    assert changes.set["active"] is False
    assert changes.set["born"] == dt.datetime(2026, 12, 1, 10, 0)
    assert changes.set["born"].tzinfo is None
    assert set(changes.set) == {
        "name",
        "age",
        "big",
        "score",
        "price",
        "active",
        "born",
    }


def test_an_id_field_is_checked_as_an_id() -> None:
    owner = "6554a1f0c3b2d4e5f6a7b8cb"
    changes = parse_changes(DOC, _form(f_owner=owner))
    assert changes.set["owner"] == ObjectId(owner)
    bad = parse_changes(DOC, _form(f_owner="nope"))
    assert any("not a valid ObjectId" in e for e in bad.errors)
    assert bad.set == {}


@pytest.mark.parametrize(
    "name, text, expected",
    [
        ("age", "thirty", "not a valid number"),
        ("age", "3.5", "not a valid number"),
        ("score", "abc", "not a valid number"),
        ("price", "oops", "not a valid number"),
        ("active", "maybe", "choose true or false"),
        ("born", "yesterday", "not a valid date"),
    ],
)
def test_a_value_that_does_not_fit_is_an_error_not_a_change(
    name: str, text: str, expected: str
) -> None:
    changes = parse_changes(DOC, _form(**{f"f_{name}": text}))
    assert name not in changes.set
    assert any(name in e and expected in e for e in changes.errors), (
        changes.errors
    )


def test_nested_values_are_edited_as_json() -> None:
    changes = parse_changes(
        DOC,
        _form(
            f_address='{"city": "Oslo", "zip": 123}',
            f_tags='["x"]',
            f_note='"hello"',
        ),
    )
    assert changes.errors == []
    assert changes.set["address"] == {"city": "Oslo", "zip": 123}
    assert changes.set["tags"] == ["x"]
    assert changes.set["note"] == "hello"


def test_broken_json_is_an_error() -> None:
    changes = parse_changes(DOC, _form(f_address="{oops"))
    assert len(changes.errors) == 1
    assert changes.errors[0].startswith("address:")
    assert "Expecting" in changes.errors[0]
    assert "address" not in changes.set


def test_locked_fields_cannot_be_changed_by_a_crafted_form() -> None:
    changes = parse_changes(
        DOC,
        _form(
            f__id="000000000000000000000000",
            f_blob="x",
        ),
    )
    assert changes.empty()


def test_the_write_is_guarded_by_the_old_values_of_the_changed_fields() -> (
    None
):
    guard = guard_filter(DOC, {"name": "Anne", "extra": 1, "age": 31})
    assert guard == {
        "_id": OID,
        "name": "Anna",
        "extra": {"$exists": False},
        "age": 30,
    }


@pytest.mark.parametrize(
    "text", ["not json", "{oops", '{"$set": {"flag": {"$oid": "x"}}}']
)
def test_text_that_is_not_json_is_a_form_error_with_a_hint(text: str) -> None:
    with pytest.raises(FormError) as error:
        read_json(text)
    assert error.value.beanie_hint
    assert "Write" in error.value.beanie_hint


def test_a_form_text_nested_too_deep_is_a_form_error_not_a_crash() -> None:
    text = "[" * 150 + "]" * 150
    with pytest.raises(FormError) as caught:
        read_json(text)
    assert "the text is not JSON" in str(caught.value)
    assert caught.value.beanie_hint is not None
    assert "Write the document as JSON" in caught.value.beanie_hint


def test_a_field_text_nested_too_deep_is_a_field_error_not_a_crash() -> None:
    deep = "[" * 150 + "]" * 150
    changes = parse_changes(DOC, _form(f_tags=deep))
    assert changes.set == {}
    assert len(changes.errors) == 1
    assert changes.errors[0].startswith("tags:")


def test_a_native_uuid_is_shown_as_binary_subtype_4_not_refused() -> None:
    value = uuid.UUID("12345678-1234-5678-1234-567812345678")
    assert json.dumps(to_ejson({"value": value}, typed=True)) == (
        '{"value": {"$binary": {"base64": "EjRWeBI0VngSNFZ4EjRWeA==", '
        '"subType": "04"}}}'
    )


def _row(key: str, depth: int = 0) -> dict[str, Any]:
    return {"key": key, "depth": depth}


def _headings(rows: list[dict[str, Any]]) -> list[tuple[str, str | None]]:
    return [(r["key"], r.get("heading")) for r in rows]


def test_without_fieldsets_the_rows_stay_as_they_are() -> None:
    rows = [_row("name"), _row("price")]
    assert arranged(rows, ()) is rows


def test_fieldsets_order_the_rows_and_name_the_first_of_each() -> None:
    rows = arranged(
        [_row("name"), _row("price"), _row("kind")],
        [("Pricing", ("price", "kind")), (None, ("name",))],
    )
    assert _headings(rows) == [
        ("price", "Pricing"),
        ("kind", None),
        ("name", None),
    ]


def test_the_rows_inside_a_field_follow_it() -> None:
    rows = arranged(
        [_row("tags"), _row("0", 1), _row("1", 1), _row("name")],
        [("Main", ("name", "tags"))],
    )
    assert [(r["key"], r.get("heading")) for r in rows] == [
        ("name", "Main"),
        ("tags", None),
        ("0", None),
        ("1", None),
    ]


def test_a_row_the_model_does_not_show_or_names_twice_is_left_out_once() -> (
    None
):
    rows = arranged(
        [_row("name"), _row("kind")],
        [("Primary", ("name", "price")), ("Secondary", ("name", "kind"))],
    )
    assert _headings(rows) == [("name", "Primary"), ("kind", "Secondary")]


def test_rows_in_no_fieldset_come_last_under_other() -> None:
    rows = arranged(
        [_row("tags"), _row("name"), _row("kind")], [("Main", ("name",))]
    )
    assert _headings(rows) == [
        ("name", "Main"),
        ("tags", "Other"),
        ("kind", None),
    ]


def test_a_string_longer_than_the_limit_is_a_shortened_one_anywhere_in_a_value() -> (
    None
):
    assert is_shortened("abcd", 3)
    assert not is_shortened("abc", 3)
    assert is_shortened({"a": {"b": "abcd"}}, 3)
    assert is_shortened(["ab", ["abcd"]], 3)
    assert is_shortened(("abcd",), 3)
    assert not is_shortened({"a": ["ab", 5, None]}, 3)
    assert not is_shortened(12345, 3)


def test_a_text_widget_field_with_named_values_offers_them() -> None:
    document = {"_id": 1, "state": "open", "count": 5, "kind": "x"}
    rows = {r.name: r for r in fields_for_edit(document)}
    options = {
        "state": ["open", "closed"],
        "count": ["5", "6"],
        "kind": ["only"],
    }
    assert named_values(rows["state"], options) == ["open", "closed"]
    assert named_values(rows["count"], options) == ["5", "6"]
    assert named_values(rows["kind"], options) == ["only", "x"]
    assert named_values(rows["state"], {}) == []
    held = {"state": ["closed", "draft"]}
    assert named_values(rows["state"], held) == ["closed", "draft", "open"]
