"""Stored data decoding and validation errors: StoredDataError (never leaking
stored values), UnknownClassValueError on bad family class keys, field decoding
refusals (Pattern, BsonBinary), and native Rust decoder fallback / propagation.
"""

import datetime
import decimal
import struct
from typing import Any

import beanie_core
import bson
import pytest
from bson import DBRef, Decimal128, Int64, ObjectId
from pydantic import BaseModel, ValidationError

import beanie.exceptions as errors
from beanie import Document
from beanie._odm.binding import family_of
from beanie._odm.custom_types.bson.binary import BsonBinary
from beanie._odm.utils.parsing import parse_obj
from beanie.exceptions import (
    StateError,
    StoredDataError,
    UnknownClassValueError,
)
from beanie.fields import PydanticObjectId, Sensitive
from tests.support.database import init

pytestmark = pytest.mark.feature

SECRET_VALUE = "hunter2-stored-secret"


class PostalAddressPart(BaseModel):
    postal_code: int


class CustomerRecord(Document):
    name: str
    age: int = 0
    pin: Sensitive[int] = 0
    address: PostalAddressPart | None = None

    class Settings:
        name = "stored_errors_customers"


class SubscriptionPlan(Document):
    tier: int = 0

    class Settings:
        is_root = True


class EnterprisePlan(SubscriptionPlan):
    seats: int = 0


class ShapeFamily(Document):
    class Settings:
        is_root = True


class CircleShape(ShapeFamily):
    radius: float = 1.0


class BinaryHolderPart(BaseModel):
    payload: BsonBinary


# ---- StoredDataError on bad database rows -----------------------------------


async def test_bad_row_in_find_raises_stored_data_error_with_cause() -> None:
    async with init(CustomerRecord, skip_search_indexes=True):
        row_id = bson.ObjectId()
        await CustomerRecord.get_pymongo_collection().insert_one(
            {"_id": row_id, "name": "Ann", "age": "not a number"}
        )
        with pytest.raises(StoredDataError) as caught:
            await CustomerRecord.find().to_list()
        error = caught.value
        assert isinstance(error, StateError)
        assert error.beanie_code == "stored_data_invalid"
        assert error.beanie_hint == (
            "Fix the row in the database, or migrate the data to the model. "
            "The values are left out of this text on purpose."
        )
        assert isinstance(error.__cause__, ValidationError)
        assert "stored_errors_customers" in str(error)
        assert str(row_id) in str(error)
        assert "CustomerRecord" in str(error)
        assert "age" in str(error)
        assert "int_parsing" in str(error)
        assert "not a number" not in str(error)


async def test_stored_data_error_never_leaks_sensitive_field_value() -> None:
    async with init(CustomerRecord, skip_search_indexes=True):
        await CustomerRecord.get_pymongo_collection().insert_one(
            {"name": "Ann", "pin": SECRET_VALUE}
        )
        with pytest.raises(StoredDataError) as caught:
            await CustomerRecord.find().to_list()
        error = caught.value
        assert "pin" in str(error)
        for text in (str(error), error.message, error.beanie_hint or ""):
            assert SECRET_VALUE not in text


async def test_stored_data_error_names_nested_field_path() -> None:
    async with init(CustomerRecord, skip_search_indexes=True):
        await CustomerRecord.get_pymongo_collection().insert_one(
            {"name": "Ann", "address": {"postal_code": "bad-zip"}}
        )
        with pytest.raises(StoredDataError) as caught:
            await CustomerRecord.find().to_list()
        assert "address.postal_code" in str(caught.value)
        assert "bad-zip" not in str(caught.value)


async def test_parse_obj_without_id_and_for_family_rows() -> None:
    async with init(
        CustomerRecord,
        SubscriptionPlan,
        EnterprisePlan,
        skip_search_indexes=True,
    ):
        with pytest.raises(StoredDataError) as caught:
            parse_obj(CustomerRecord, {"name": 5})
        assert "CustomerRecord" in str(caught.value)
        assert "name" in str(caught.value)

        class_key = SubscriptionPlan.beanie_model.settings.class_key
        child_id = family_of(EnterprisePlan).class_id
        with pytest.raises(StoredDataError):
            parse_obj(SubscriptionPlan, {class_key: child_id, "seats": "bad"})
        with pytest.raises(StoredDataError):
            parse_obj(SubscriptionPlan, {"tier": "bad"})


def test_parse_obj_on_plain_base_model_and_uninitialized_document() -> None:
    class PlainMetricsPart(BaseModel):
        total: int

    class UninitializedMetric(Document):
        total: int

    with pytest.raises(StoredDataError) as plain_err:
        parse_obj(PlainMetricsPart, {"total": SECRET_VALUE})
    assert SECRET_VALUE not in str(plain_err.value)

    with pytest.raises(StoredDataError) as uninit_err:
        parse_obj(UninitializedMetric, {"total": "bad"})
    assert "UninitializedMetric" in str(uninit_err.value)
    assert "total (int_parsing)" in str(uninit_err.value)


def test_user_model_constructor_still_raises_plain_validation_error() -> None:
    bad_age: Any = "abc"
    with pytest.raises(ValidationError) as caught:
        CustomerRecord(name="Ann", age=bad_age)
    assert not isinstance(caught.value, errors.BeanieError)


def test_more_than_ten_bad_fields_are_counted_not_all_listed() -> None:
    class WideInvoicePart(BaseModel):
        january: int
        february: int
        march: int
        april: int
        may: int
        june: int
        july: int
        august: int
        september: int
        october: int
        november: int
        december: int

    months = (
        "january",
        "february",
        "march",
        "april",
        "may",
        "june",
        "july",
        "august",
        "september",
        "october",
        "november",
        "december",
    )
    with pytest.raises(StoredDataError) as caught:
        parse_obj(WideInvoicePart, dict.fromkeys(months, "invalid"))
    assert "and 2 more" in str(caught.value)
    assert "(int_parsing)" in str(caught.value)


# ---- family class keys, Pattern, and BsonBinary refusals --------------------


async def test_family_row_class_key_parsing_and_unhashable_refusals() -> None:
    async with init(
        ShapeFamily,
        CircleShape,
        SubscriptionPlan,
        EnterprisePlan,
        skip_search_indexes=True,
    ):
        class_key = ShapeFamily.beanie_model.settings.class_key
        assert type(parse_obj(ShapeFamily, {"radius": 2})) is ShapeFamily

        known_row = {
            class_key: family_of(CircleShape).class_id,
            "radius": 3.0,
        }
        assert isinstance(parse_obj(ShapeFamily, known_row), CircleShape)

        for bad_value in ([1], {"nested": 1}, bytearray(b"x")):
            with pytest.raises(UnknownClassValueError) as shape_err:
                parse_obj(ShapeFamily, {class_key: bad_value})
            assert "ShapeFamily" in str(shape_err.value)
            assert "no class with that value" in str(shape_err.value)
            assert shape_err.value.beanie_hint == (
                "The class value of the row must be one class name "
                "(a string), not a list or a dict: fix or migrate the row."
            )

            with pytest.raises(UnknownClassValueError) as plan_err:
                parse_obj(SubscriptionPlan, {class_key: bad_value})
            assert "SubscriptionPlan" in str(plan_err.value)
            assert "no class with that value" in str(plan_err.value)
            assert plan_err.value.beanie_hint == (
                "The class value of the row must be one class name "
                "(a string), not a list or a dict: fix or migrate the row."
            )


@pytest.mark.parametrize(
    "value", [5, "not base64!", None], ids=["int", "str", "none"]
)
def test_invalid_bson_binary_input_is_a_validation_error(value: Any) -> None:
    with pytest.raises(ValidationError):
        BinaryHolderPart(payload=value)


def test_valid_base64_str_and_bytes_decode_as_bson_binary() -> None:
    assert BinaryHolderPart(payload="//4=").payload == bson.Binary(b"\xff\xfe")
    assert BinaryHolderPart(payload=b"ab").payload == bson.Binary(b"ab")


# ---- native Rust decoder error paths (beanie_core.Decoder) ------------------


DECODER_CLASSES: dict[str, Any] = {
    "object_id": ObjectId,
    "typed_object_id": PydanticObjectId,
    "decimal": decimal.Decimal,
    "decimal128_from_bid": Decimal128.from_bid,
    "datetime": datetime.datetime,
    "dbref": DBRef,
    "int64": Int64,
}


class CustomDecoderError(Exception):
    pass


def _raise_custom(*args: Any) -> Any:
    raise CustomDecoderError("from the class")


def _make_decoder(plan: Any = None, **overrides: Any) -> beanie_core.Decoder:
    return beanie_core.Decoder(plan, {**DECODER_CLASSES, **overrides})


def _pack_doc(body: bytes, length: int | None = None) -> bytes:
    true_length = 4 + len(body) + 1
    head = struct.pack("<i", true_length if length is None else length)
    return head + body + b"\x00"


def _pack_element(kind: int, key: bytes, value: bytes) -> bytes:
    return bytes([kind]) + key + b"\x00" + value


def _decimal_bid(coefficient: int, exponent: int = 0) -> bytes:
    high = ((exponent + 6176) << 49) | (coefficient >> 64)
    low = coefficient & (2**64 - 1)
    return struct.pack("<QQ", low, high)


@pytest.mark.parametrize(
    "plan, expected_exc, expected_msg",
    [
        ((), IndexError, "tuple index out of range"),
        ((1, 2), TypeError, "'int' object is not an instance of 'str'"),
        (("m",), IndexError, "tuple index out of range"),
        (
            ("m", {1: "d"}),
            TypeError,
            "'int' object is not an instance of 'str'",
        ),
        (("m", {"field": ("zz", 1)}), Exception, 'unknown plan tag "zz"'),
        (
            ("m", {"field": 5}),
            TypeError,
            "'int' object is not an instance of 'tuple'",
        ),
        (("l", ("zz", 1)), Exception, 'unknown plan tag "zz"'),
        (("v", ("zz", 1)), Exception, 'unknown plan tag "zz"'),
        (("l",), IndexError, "tuple index out of range"),
        (("v", 7), TypeError, "'int' object is not an instance of 'tuple'"),
    ],
)
def test_bad_decoder_plan_fails_at_build_without_fallback(
    plan: Any, expected_exc: type[Exception], expected_msg: str
) -> None:
    with pytest.raises(expected_exc) as caught:
        _make_decoder(plan)
    assert type(caught.value) is expected_exc
    assert expected_msg in str(caught.value)


@pytest.mark.parametrize("missing", sorted(DECODER_CLASSES))
def test_missing_decoder_class_names_it_at_build(missing: str) -> None:
    reduced = {k: v for k, v in DECODER_CLASSES.items() if k != missing}
    with pytest.raises(Exception) as caught:
        beanie_core.Decoder(None, reduced)
    assert type(caught.value) is Exception
    assert str(caught.value) == f'missing class "{missing}"'


@pytest.mark.parametrize("data", [b"", b"\x01", b"\x05\x00\x00"])
def test_truncated_document_header_falls_back(data: bytes) -> None:
    with pytest.raises(beanie_core.DecodeFallback):
        _make_decoder().decode(data)


@pytest.mark.parametrize(
    "kind, partial",
    [
        (0x08, b""),
        (0x10, b"\x01\x02"),
        (0x12, b"\x01\x02\x03"),
        (0x01, b"\x00" * 7),
        (0x07, b"\x00" * 11),
        (0x09, b"\x00" * 7),
        (0x13, b"\x00" * 15),
        (0x02, b"\x00\x00"),
    ],
)
def test_truncated_bson_value_falls_back(kind: int, partial: bytes) -> None:
    data = struct.pack("<i", 7) + bytes([kind]) + b"k\x00" + partial
    with pytest.raises(beanie_core.DecodeFallback):
        _make_decoder().decode(data)


def test_malformed_keys_booleans_and_strings_fall_back() -> None:
    with pytest.raises(beanie_core.DecodeFallback):
        _make_decoder().decode(struct.pack("<i", 8) + b" abc")
    with pytest.raises(beanie_core.DecodeFallback):
        _make_decoder().decode(
            _pack_doc(_pack_element(0x0A, b"\xff\xfe", b""))
        )
    with pytest.raises(beanie_core.DecodeFallback):
        _make_decoder().decode(
            _pack_doc(_pack_element(0x08, b"flag", b"\x02"))
        )

    bad_strings = [
        struct.pack("<i", 0),
        struct.pack("<i", 3) + b"abc",
        struct.pack("<i", 3) + b"a\xff\x00",
        struct.pack("<i", 50) + b"a\x00",
    ]
    for raw in bad_strings:
        with pytest.raises(beanie_core.DecodeFallback):
            _make_decoder().decode(
                _pack_doc(_pack_element(0x02, b"text", raw))
            )


@pytest.mark.parametrize(
    "terminator, length_delta",
    [(b"\x01", 0), (b"\x00", 1), (b"\x00", -1)],
)
def test_malformed_array_boundaries_fall_back(
    terminator: bytes, length_delta: int
) -> None:
    body = _pack_element(0x0A, b"0", b"")
    array = (
        struct.pack("<i", 4 + len(body) + 1 + length_delta) + body + terminator
    )
    with pytest.raises(beanie_core.DecodeFallback):
        _make_decoder().decode(_pack_doc(_pack_element(0x04, b"items", array)))


def test_unsupported_array_type_bad_doc_end_overflow_and_depth_fall_back() -> (
    None
):
    unsupported_array = _pack_doc(_pack_element(0x11, b"0", b"\x00" * 8))
    with pytest.raises(beanie_core.DecodeFallback):
        _make_decoder().decode(
            _pack_doc(_pack_element(0x04, b"items", unsupported_array))
        )

    bad_inner = struct.pack("<i", 5) + b"\x01"
    with pytest.raises(beanie_core.DecodeFallback):
        _make_decoder().decode(
            _pack_doc(_pack_element(0x03, b"nested", bad_inner))
        )

    deep = struct.pack("<i", 5) + b"\x00"
    for _ in range(150):
        deep = _pack_doc(_pack_element(0x04, b"0", deep))
    with pytest.raises(beanie_core.DecodeFallback):
        _make_decoder().decode(deep)

    short_array = (
        struct.pack("<i", 8) + b"\x10" + b"0\x00" + struct.pack("<i", 1)
    )
    body = b"\x04items\x00" + short_array
    with pytest.raises(beanie_core.DecodeFallback):
        _make_decoder().decode(struct.pack("<i", 4 + len(body)) + body)


def test_decimal128_over_34_digits_falls_back_only_with_decimal_plan() -> None:
    data = _pack_doc(_pack_element(0x13, b"price", _decimal_bid(10**34)))
    with pytest.raises(beanie_core.DecodeFallback):
        _make_decoder(("m", {"price": "d"})).decode(data)
    plain = _make_decoder().decode(data)
    assert plain["price"].bid == _decimal_bid(10**34)


@pytest.mark.parametrize(
    "kind, value, class_name, plan",
    [
        (0x07, b"\x00" * 12, "object_id", None),
        (0x07, b"\x00" * 12, "typed_object_id", ("m", {"val": "o"})),
        (0x09, struct.pack("<q", 0), "datetime", None),
        (0x12, struct.pack("<q", 1), "int64", None),
        (0x13, _decimal_bid(1), "decimal128_from_bid", None),
        (0x13, _decimal_bid(1), "decimal", ("m", {"val": "d"})),
    ],
)
def test_decoder_propagates_user_class_exception(
    kind: int, value: bytes, class_name: str, plan: Any
) -> None:
    data = _pack_doc(_pack_element(kind, b"val", value))
    with pytest.raises(CustomDecoderError, match="from the class"):
        _make_decoder(plan, **{class_name: _raise_custom}).decode(data)


def test_decoder_dbref_error_propagation_and_non_plain_dbref_fallback() -> (
    None
):
    inner = _pack_doc(
        _pack_element(0x02, b"$ref", struct.pack("<i", 2) + b"c\x00")
        + _pack_element(0x10, b"$id", struct.pack("<i", 1))
    )
    with pytest.raises(CustomDecoderError):
        _make_decoder(dbref=_raise_custom).decode(
            _pack_doc(_pack_element(0x03, b"ref", inner))
        )

    for keys in ([b"$ref"], [b"$id"], [b"$ref", b"$id", b"$db"]):
        body = b"".join(
            _pack_element(0x10, key, struct.pack("<i", 1)) for key in keys
        )
        with pytest.raises(beanie_core.DecodeFallback):
            _make_decoder().decode(
                _pack_doc(_pack_element(0x03, b"ref", _pack_doc(body)))
            )

    nested_oid = _pack_doc(_pack_element(0x07, b"0", b"\x00" * 12))
    with pytest.raises(CustomDecoderError):
        _make_decoder(object_id=_raise_custom).decode(
            _pack_doc(_pack_element(0x04, b"items", nested_oid))
        )
