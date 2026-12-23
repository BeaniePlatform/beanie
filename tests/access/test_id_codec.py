"""ID codec parsing, strict integer and UUID rules, `_id_kind` mapping,
and `InvalidIdError` hierarchy and pydantic `ValidationError` wrapping."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from bson import Binary, ObjectId
from pydantic import TypeAdapter, ValidationError

from beanie import Document
from beanie._codec.ids import IdCodec, uuid_binary
from beanie._odm.fields.link import _convert_id, _id_of_class
from beanie.exceptions import (
    AccessError,
    InvalidIdError,
    ModelError,
    UsageError,
)
from beanie.platform.access._ejson import GUESS, coerce_ids
from beanie.platform.access._service import _id_kind
from beanie.platform.introspection._ir import (
    CollectionSchema,
    ObjectType,
    Scalar,
)

pytestmark = pytest.mark.unit

HEX = "507f1f77bcf86cd799439011"
OID = ObjectId(HEX)
BIG_INT = 5_000_000_001

OBJECT_ID_CANDIDATES = [
    HEX,
    HEX.upper(),
    "abc",
    "",
    HEX[:-1],
    HEX + "0",
    " " + HEX,
    HEX + " ",
    "12characters",
    "٣" * 24,
]

FULLWIDTH_ONE = chr(0xFF11)
FULLWIDTH_TWO = chr(0xFF12)
UID = uuid.UUID("12345678-1234-5678-1234-567812345678")

GOOD_INTS = [
    "0",
    "42",
    "-7",
    "007",
    "9223372036854775807",
    "-9223372036854775808",
]
BAD_INTS = [
    " 12",
    "12 ",
    "+12",
    "1_0",
    FULLWIDTH_ONE + FULLWIDTH_TWO,
    chr(0x661) + chr(0x662),
    "",
    "-",
    "--1",
    "1.0",
    "0x10",
    "12\n",
]

MIXED_UUID = "abcdef12-ABCD-abcd-ABCD-abcdef123456"
GOOD_UUIDS = [str(UID), MIXED_UUID, MIXED_UUID.upper(), MIXED_UUID.lower()]
BAD_UUIDS = [
    "12345678-12g4-5678-1234-567812345678",
    "1234567g-1234-5678-1234-567812345678",
    MIXED_UUID[:-1] + "g",
    UID.hex,
    "{" + str(UID) + "}",
    "urn:uuid:" + str(UID),
    str(UID)[:-1],
    "1234567-81234-5678-1234-567812345678",
    str(UID).replace("1", FULLWIDTH_ONE, 1),
    str(UID) + "\n",
    " " + str(UID),
    "",
]


class LinkTarget(Document):
    name: str


class CustomUuid(uuid.UUID):
    pass


def _schema(*kinds: Scalar) -> CollectionSchema:
    return CollectionSchema(
        name="records",
        kind="collection",
        source="inferred",
        id_type=tuple(kinds),
        root=ObjectType(),
    )


# --------------------------------------------------------- ObjectId & GUESS


@pytest.mark.parametrize("text", OBJECT_ID_CANDIDATES)
def test_object_id_kind_parses_only_24_ascii_hex_chars(text: str) -> None:
    if text in (HEX, HEX.upper()):
        assert coerce_ids({"_id": text}, "objectId") == {"_id": OID}
    else:
        with pytest.raises(AccessError, match="not a valid ObjectId"):
            coerce_ids({"_id": text}, "objectId")


@pytest.mark.parametrize("text", OBJECT_ID_CANDIDATES)
def test_guess_kind_converts_valid_object_id_or_keeps_text(text: str) -> None:
    expected: ObjectId | str = OID if text in (HEX, HEX.upper()) else text
    assert coerce_ids({"_id": text}, GUESS) == {"_id": expected}


def test_guess_kind_applies_inside_operators_and_logic() -> None:
    query = {"$or": [{"_id": {"$in": [HEX, "plain"]}}, {"_id": {"$ne": HEX}}]}
    assert coerce_ids(query, GUESS) == {
        "$or": [{"_id": {"$in": [OID, "plain"]}}, {"_id": {"$ne": OID}}]
    }


# -------------------------------------------------------- strict int & UUID


@pytest.mark.parametrize("text", GOOD_INTS)
def test_strict_integer_id_accepts_ascii_digits_with_optional_minus(
    text: str,
) -> None:
    assert coerce_ids({"_id": text}, "int") == {"_id": int(text)}


@pytest.mark.parametrize("text", BAD_INTS)
def test_strict_integer_id_refuses_other_forms(text: str) -> None:
    with pytest.raises(AccessError, match="integer"):
        coerce_ids({"_id": text}, "int")


@pytest.mark.parametrize("text", BAD_INTS)
def test_strict_integer_rule_holds_in_operators_and_logic(text: str) -> None:
    queries: tuple[dict[str, Any], ...] = (
        {"_id": {"$eq": text}},
        {"_id": {"$ne": text}},
        {"_id": {"$gt": text}},
        {"_id": {"$in": ["1", text]}},
        {"_id": {"$nin": [text]}},
        {"$or": [{"_id": text}]},
        {"$and": [{"$nor": [{"_id": text}]}]},
    )
    for query in queries:
        with pytest.raises(AccessError, match="integer"):
            coerce_ids(query, "int")


@pytest.mark.parametrize("text", GOOD_UUIDS)
def test_strict_uuid_id_accepts_36_char_hyphenated_form(text: str) -> None:
    assert coerce_ids({"_id": text}, "uuid") == {
        "_id": Binary.from_uuid(uuid.UUID(text))
    }


@pytest.mark.parametrize("text", BAD_UUIDS)
def test_strict_uuid_id_refuses_other_forms_with_hint(text: str) -> None:
    with pytest.raises(AccessError, match="not a valid UUID") as caught:
        coerce_ids({"_id": text}, "uuid")
    assert "36 character" in str(caught.value)


@pytest.mark.parametrize("text", BAD_UUIDS)
def test_strict_uuid_rule_holds_in_operators_and_logic(text: str) -> None:
    queries: tuple[dict[str, Any], ...] = (
        {"_id": {"$in": [str(UID), text]}},
        {"_id": {"$ne": text}},
        {"$or": [{"_id": text}]},
    )
    for query in queries:
        with pytest.raises(AccessError, match="not a valid UUID"):
            coerce_ids(query, "uuid")


def test_non_strict_uuid_codec_and_link_helpers_keep_tolerance() -> None:
    codec = IdCodec(uuid.UUID)
    assert codec.read(UID.hex) == UID
    assert codec.read("{" + str(UID) + "}") == UID
    assert codec.read(str(UID)) == UID

    assert _id_of_class(uuid.UUID, UID.hex) == UID
    assert _id_of_class(uuid.UUID, "{" + str(UID) + "}") == UID
    assert type(_id_of_class(uuid.UUID, CustomUuid(int=UID.int))) is CustomUuid


# ----------------------------------------------------------- _id_kind mapping


@pytest.mark.parametrize(
    "kinds, expected",
    [
        ([Scalar("int")], "int"),
        ([Scalar("long")], "int"),
        ([Scalar("int"), Scalar("long")], "int"),
        ([Scalar("long"), Scalar("int")], "int"),
        ([Scalar("binData", 4)], "uuid"),
        ([Scalar("objectId")], "objectId"),
        ([Scalar("binData", 0)], "binData"),
        ([Scalar("int"), Scalar("string")], "guess"),
        ([Scalar("long"), Scalar("objectId")], "guess"),
    ],
)
def test_id_kind_follows_collection_schema(
    kinds: list[Scalar], expected: str
) -> None:
    assert _id_kind(_schema(*kinds)) == expected


def test_long_id_text_coerces_to_integer() -> None:
    assert coerce_ids(
        {"_id": str(BIG_INT)}, _id_kind(_schema(Scalar("long")))
    ) == {"_id": BIG_INT}


# ----------------------------------------------------------- InvalidIdError


def test_invalid_id_error_keeps_access_model_and_usage_parents() -> None:
    assert issubclass(InvalidIdError, AccessError)
    assert issubclass(InvalidIdError, ModelError)
    assert issubclass(InvalidIdError, UsageError)
    assert InvalidIdError.beanie_code == "invalid_id_value"


@pytest.mark.parametrize(
    "kind, bad, named",
    [
        ("objectId", "zz", "ObjectId"),
        ("objectId", "a" * 12, "ObjectId"),
        ("int", "abc", "integer"),
        ("uuid", "x", "UUID"),
    ],
)
def test_data_service_wraps_pydantic_validation_error_in_invalid_id_error(
    kind: str, bad: str, named: str
) -> None:
    with pytest.raises(InvalidIdError) as caught:
        coerce_ids({"_id": bad}, kind)
    assert isinstance(caught.value, AccessError)
    assert named in f"{caught.value} {caught.value.beanie_hint}"
    if bad != "a" * 12:
        assert isinstance(caught.value.__cause__, ValidationError)


@pytest.mark.parametrize(
    "kind, bad",
    [
        ("int", " 12"),
        ("int", "+12"),
        ("int", "1_0"),
        ("uuid", "0" * 32),
    ],
)
def test_strict_beanie_only_refusals_have_no_pydantic_cause(
    kind: str, bad: str
) -> None:
    with pytest.raises(InvalidIdError) as caught:
        coerce_ids({"_id": bad}, kind)
    assert caught.value.__cause__ is None


def test_pydantic_type_adapter_accepts_the_lax_forms_beanie_refuses() -> None:
    assert TypeAdapter(int).validate_python(" 12") == 12
    assert TypeAdapter(int).validate_python("+12") == 12
    assert TypeAdapter(int).validate_python("1_0") == 10
    assert TypeAdapter(uuid.UUID).validate_python("0" * 32) == uuid.UUID(
        "0" * 32
    )


def test_link_convert_id_raises_the_same_invalid_id_error() -> None:
    with pytest.raises(InvalidIdError) as caught:
        _convert_id(LinkTarget, "zz")
    assert isinstance(caught.value, ModelError)
    assert isinstance(caught.value.__cause__, ValidationError)
    assert "ObjectId" in f"{caught.value} {caught.value.beanie_hint}"


def test_codec_parse_returns_value_or_raises_invalid_id_error() -> None:
    codec = IdCodec(ObjectId)
    text = "65f000000000000000000001"
    assert codec.parse(text) == ObjectId(text)
    with pytest.raises(InvalidIdError):
        codec.parse("zz")


def test_the_refusal_of_an_id_never_quotes_the_value() -> None:
    """SEC-AUDIT S3-009: a text a client typed is not echoed by any door."""
    for text in ("secret-text", "12x"):
        for codec in (IdCodec(ObjectId), IdCodec(int)):
            with pytest.raises(InvalidIdError) as caught:
                codec.parse(text)
            assert text not in str(caught.value)
            assert "is not a valid" in str(caught.value)
            assert caught.value.beanie_hint
    with pytest.raises(InvalidIdError) as caught:
        uuid_binary("secret-text")
    assert "secret-text" not in str(caught.value)


@pytest.mark.parametrize("kind", ["int", "uuid"])
def test_the_data_service_refuses_an_integer_or_uuid_id_without_the_value(
    kind: str,
) -> None:
    with pytest.raises(AccessError) as caught:
        coerce_ids({"_id": "secret-text"}, kind)
    assert "secret-text" not in str(caught.value)
    assert caught.value.beanie_hint
