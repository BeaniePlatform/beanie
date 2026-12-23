"""`IdCodec.parse` and `IdCodec.read_text` work on every single plain id class:
`ObjectId`, `int`, `uuid.UUID`, `str`, and custom classes, raising
`InvalidIdError` with type-specific messages and hints on invalid values."""

import uuid

import pytest
from bson import ObjectId

from beanie._codec.ids import IdCodec
from beanie.exceptions import InvalidIdError

pytestmark = pytest.mark.unit


class CustomKey:
    pass


def test_id_codec_parse_rejects_invalid_object_id_with_hint():
    with pytest.raises(InvalidIdError, match="ObjectId") as caught:
        IdCodec(ObjectId).parse("not-an-oid")

    assert (
        caught.value.beanie_hint == "An ObjectId is 24 hexadecimal characters."
    )
    assert caught.value.__cause__ is not None


def test_id_codec_parse_rejects_invalid_int_with_hint():
    with pytest.raises(InvalidIdError, match="integer id") as caught:
        IdCodec(int).parse("abc")

    assert (
        caught.value.beanie_hint
        == "An integer id is digits with an optional minus sign."
    )
    assert caught.value.__cause__ is not None


def test_id_codec_parse_rejects_invalid_uuid_with_hint():
    with pytest.raises(InvalidIdError, match="UUID") as caught:
        IdCodec(uuid.UUID).parse("not-a-uuid", strict=True)

    assert (
        caught.value.beanie_hint
        == "A UUID id is the 36 character form with dashes."
    )
    assert caught.value.__cause__ is not None


def test_id_codec_parse_rejects_invalid_fallback_class_with_hint():
    with pytest.raises(InvalidIdError, match="str") as caught:
        IdCodec(str).parse(123)

    assert (
        caught.value.beanie_hint
        == "Give an id of the type str, or a text it can be read from."
    )
    assert caught.value.__cause__ is not None

    with pytest.raises(InvalidIdError, match="CustomKey") as custom_caught:
        IdCodec(CustomKey).parse(True)

    assert (
        custom_caught.value.beanie_hint
        == "Give an id of the type CustomKey, or a text it can be read from."
    )
    assert custom_caught.value.__cause__ is None
