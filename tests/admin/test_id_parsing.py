"""Unit tests for strict document _id parsing and invalid _id filter error reporting."""

from __future__ import annotations

import pytest

from beanie.exceptions import FilterError
from beanie.platform.admin._browse import (
    Condition,
    build_filter,
    coerce,
    parse_query,
)
from beanie.platform.introspection._ir import FieldSchema, ObjectType, Scalar

pytestmark = pytest.mark.unit

BAD_INTEGER_IDS = [
    " 12",
    "12 ",
    "+12",
    "1_0",
    chr(0xFF11) + chr(0xFF12),
    chr(0x661) + chr(0x662),
    "1.0",
    "",
]
UNKNOWN_ID = FieldSchema("_id", ())


def _id_field(kind: str) -> FieldSchema:
    return FieldSchema("_id", (Scalar(kind),))


def _root_of(kind: str) -> ObjectType:
    return ObjectType(fields=(_id_field(kind),))


@pytest.mark.parametrize("kind", ["int", "long"])
@pytest.mark.parametrize(
    "text, value",
    [("0", 0), ("42", 42), ("-7", -7), ("9223372036854775807", 2**63 - 1)],
)
def test_an_integer_id_text_is_digits_with_an_optional_minus(
    kind: str, text: str, value: int
) -> None:
    assert coerce(text, _id_field(kind), document_id=True) == value


@pytest.mark.parametrize("kind", ["int", "long"])
@pytest.mark.parametrize("text", BAD_INTEGER_IDS)
def test_every_other_text_stays_a_text_for_an_integer_id(
    kind: str, text: str
) -> None:
    got = coerce(text, _id_field(kind), document_id=True)
    assert got == text
    assert isinstance(got, str)


def test_the_id_filter_of_the_panel_uses_the_same_rule() -> None:
    root = _root_of("int")
    assert build_filter([Condition("_id", "is", "12")], root) == {"_id": 12}
    for text, op in ((" 12", "is"), ("+12", "is_not")):
        with pytest.raises(FilterError) as caught:
            build_filter([Condition("_id", op, text)], root)
        assert "is not a valid integer id" in str(caught.value)
        assert "digits" in caught.value.beanie_hint


@pytest.mark.parametrize("text", BAD_INTEGER_IDS[:-2])
def test_an_id_of_no_known_type_keeps_the_text_too(text: str) -> None:
    got = coerce(text, UNKNOWN_ID, document_id=True)
    assert got == text
    assert isinstance(got, str)


def test_an_id_of_no_known_type_still_reads_numbers_in_plain_form() -> None:
    assert coerce("12", UNKNOWN_ID, document_id=True) == 12
    assert coerce("-7", UNKNOWN_ID, document_id=True) == -7
    assert coerce("12.5", UNKNOWN_ID, document_id=True) == 12.5
    assert coerce("1e3", UNKNOWN_ID, document_id=True) == 1000.0


@pytest.mark.parametrize(
    "text, value",
    [("-1.5", -1.5), ("1e-3", 0.001), ("1e+3", 1000.0), ("0.25", 0.25)],
)
def test_an_id_of_no_known_type_reads_plain_floats(
    text: str, value: float
) -> None:
    got = coerce(text, UNKNOWN_ID, document_id=True)
    assert got == value
    assert isinstance(got, float)


@pytest.mark.parametrize("text", ["5.", ".5", "1e", "e3", "--1", "1.5.2"])
def test_an_id_of_no_known_type_keeps_malformed_floats_as_text(
    text: str,
) -> None:
    assert coerce(text, UNKNOWN_ID, document_id=True) == text


@pytest.mark.parametrize("text", [" 1.5", "+1.5", ".5", "nan", "inf"])
def test_a_double_id_reads_only_the_plain_form(text: str) -> None:
    assert coerce(text, _id_field("double"), document_id=True) == text


def test_a_field_named_id_inside_an_object_is_an_ordinary_field() -> None:
    root = ObjectType(
        fields=(
            _id_field("int"),
            FieldSchema(
                "meta",
                (ObjectType(fields=(_id_field("int"),)),),
            ),
        )
    )
    assert build_filter([Condition("meta._id", "is", " 12")], root) == {
        "meta._id": 12
    }
    with pytest.raises(FilterError) as caught:
        build_filter([Condition("_id", "is", " 12")], root)
    assert "is not a valid integer id" in str(caught.value)
    assert "digits" in caught.value.beanie_hint


def test_ordinary_numeric_fields_keep_flexible_parsing() -> None:
    age = FieldSchema("age", (Scalar("int"),))
    assert coerce(" 12", age) == 12
    assert coerce("+12", age) == 12
    assert coerce("1_0", age) == 10
    price = FieldSchema("price", (Scalar("double"),))
    assert coerce(" 1.5", price) == 1.5
    assert coerce("+1.5", price) == 1.5
    assert coerce(".5", price) == 0.5


@pytest.mark.parametrize("text", [" 12", "+12", "abc", "1.5", ""])
def test_a_bad_integer_id_is_an_error_with_a_hint(text: str) -> None:
    with pytest.raises(FilterError) as caught:
        build_filter([Condition("_id", "is", text)], _root_of("int"))
    assert "is not a valid integer id" in str(caught.value)
    assert "digits" in caught.value.beanie_hint


def test_a_bad_object_id_is_an_error_with_a_hint() -> None:
    with pytest.raises(FilterError) as caught:
        build_filter([Condition("_id", "is_not", "xyz")], _root_of("objectId"))
    assert "is not a valid ObjectId" in str(caught.value)
    assert "24" in caught.value.beanie_hint


def test_a_good_id_text_is_read_as_before() -> None:
    assert build_filter([Condition("_id", "is", "12")], _root_of("int")) == {
        "_id": 12
    }
    oid = "5f1d7f3e9b1e8a0012345678"
    got = build_filter([Condition("_id", "is", oid)], _root_of("objectId"))
    assert str(got["_id"]) == oid


def test_a_string_id_takes_any_text() -> None:
    assert build_filter(
        [Condition("_id", "is", " a b")], _root_of("string")
    ) == {"_id": " a b"}


def test_an_id_of_no_known_type_and_another_field_keep_the_text() -> None:
    unknown = ObjectType(fields=(UNKNOWN_ID,))
    assert build_filter([Condition("_id", "is", "x y")], unknown) == {
        "_id": "x y"
    }
    age = ObjectType(fields=(FieldSchema("age", (Scalar("int"),)),))
    assert build_filter([Condition("age", "is", "abc")], age) == {"age": "abc"}


def test_the_panel_page_shows_the_message_instead_of_an_empty_list() -> None:
    flt, _conditions, _order, message = parse_query(
        _root_of("int"), ["_id|is| 12"], None, None
    )
    assert flt == {}
    assert message is not None
    assert "is not a valid integer id" in message


def test_a_bad_uuid_and_a_bad_long_id_are_errors_a_mixed_id_is_not() -> None:
    for kind, expected_msg, expected_hint in (
        ("uuid", "is not a valid UUID", "UUID"),
        ("long", "is not a valid integer id", "digits"),
    ):
        with pytest.raises(FilterError) as caught:
            build_filter([Condition("_id", "is", "nope")], _root_of(kind))
        assert expected_msg in str(caught.value)
        assert expected_hint in caught.value.beanie_hint
    mixed = ObjectType(
        fields=(FieldSchema("_id", (Scalar("int"), Scalar("string"))),)
    )
    assert build_filter([Condition("_id", "is", "nope")], mixed) == {
        "_id": "nope"
    }
