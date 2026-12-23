"""Extended JSON conversion and schema-aware `_id` coercion.

Agents and web clients send JSON while MongoDB documents hold BSON types.
`beanie._codec.ejson` converts both ways (including depth limits, non-finite
floats, dates, UUIDs, and `$regex` next to other operators), and
`beanie.platform.access._ejson.coerce_ids` turns plain string `_id` values into the
collection's id type.
"""

from __future__ import annotations

import datetime as dt
import json
import math
import uuid
from typing import Any

import pytest
from bson import Binary, Decimal128, Int64, ObjectId, Regex

from beanie._codec.ejson import (
    MAX_DEPTH,
    OUTPUT_WRAPPING,
    from_ejson,
    from_json_text,
    to_ejson,
)
from beanie.exceptions import AccessError
from beanie.platform.access._ejson import coerce_ids

pytestmark = pytest.mark.unit

OID = "65f0c0ffee0123456789abcd"


def _nested_dict(depth: int) -> dict[str, Any]:
    value: dict[str, Any] = {}
    inner = value
    for _ in range(depth):
        inner["child"] = {}
        inner = inner["child"]
    return value


def _nested_list(depth: int) -> list[Any]:
    value: list[Any] = []
    for _ in range(depth):
        value = [value]
    return value


def _nested_tuple(depth: int) -> tuple[Any, ...]:
    value: tuple[Any, ...] = ()
    for _ in range(depth):
        value = (value,)
    return value


def _refuse_constant(word: str) -> Any:
    raise AssertionError(f"bare {word} in a JSON text")


class CustomFloat(float):
    """A float subclass with a custom repr (like numpy.float64)."""

    def __repr__(self) -> str:
        return "custom-float"


# ----------------------------------------------------------- Extended JSON


def test_extended_json_values_become_bson_types() -> None:
    value = from_ejson(
        {
            "oid": {"$oid": OID},
            "when": {"$date": "2024-01-02T03:04:05Z"},
            "price": {"$numberDecimal": "1.5"},
            "refs": [{"$oid": OID}],
        }
    )
    assert value["oid"] == ObjectId(OID)
    assert value["when"].isoformat() == "2024-01-02T03:04:05"
    assert value["price"] == Decimal128("1.5")
    assert value["refs"] == [ObjectId(OID)]


def test_plain_values_are_untouched() -> None:
    doc = {"count": 1, "label": "x", "nums": [1, 2], "meta": {"empty": None}}
    assert from_ejson(doc) == doc


def test_query_operators_are_not_mistaken_for_extended_json() -> None:
    doc = {"age": {"$gt": 3}, "name": {"$in": ["a"]}}
    assert from_ejson(doc) == doc


def test_documents_become_json_safe_values() -> None:
    doc = {
        "_id": ObjectId(OID),
        "when": dt.datetime(2024, 1, 2, 3, 4, 5, tzinfo=dt.UTC),
        "price": Decimal128("1.5"),
        "uid": uuid.UUID(int=1),
        "raw": b"\x00\x01",
    }
    text = json.dumps(to_ejson(doc))
    back = json.loads(text)
    assert back["_id"] == OID
    assert back["when"].startswith("2024-01-02T03:04:05")
    assert back["price"] == "1.5"
    assert back["uid"] == "00000000-0000-0000-0000-000000000001"
    assert back["raw"] == "AAE="


def test_to_ejson_walks_lists_and_nested_documents() -> None:
    value = to_ejson([{"outer": {"inner": ObjectId(OID)}}])
    assert value == [{"outer": {"inner": OID}}]


def test_to_ejson_can_keep_type_tags_for_round_trips() -> None:
    value = to_ejson({"ref": ObjectId(OID)}, typed=True)
    assert value == {"ref": {"$oid": OID}}
    assert from_ejson(value) == {"ref": ObjectId(OID)}


def test_plain_and_typed_forms_for_bson_scalars() -> None:
    oid = ObjectId("507f1f77bcf86cd799439011")
    assert to_ejson(oid) == str(oid)
    assert to_ejson(oid, typed=True) == {"$oid": str(oid)}
    assert to_ejson(Decimal128("1.5")) == "1.5"
    assert to_ejson(Decimal128("1.5"), typed=True) == {"$numberDecimal": "1.5"}
    assert to_ejson(Binary(b"ab")) == "YWI="
    assert to_ejson(b"ab", typed=True) == {
        "$binary": {"base64": "YWI=", "subType": "00"}
    }
    assert to_ejson(Int64(5)) == 5
    assert to_ejson(Int64(5), typed=True) == 5


def test_typed_uuid_is_binary_subtype_4_and_plain_uuid_is_text() -> None:
    value = uuid.UUID(int=5)
    assert to_ejson(value) == "00000000-0000-0000-0000-000000000005"
    typed = to_ejson({"uid": value}, typed=True)
    assert typed == {
        "uid": {
            "$binary": {"base64": "AAAAAAAAAAAAAAAAAAAABQ==", "subType": "04"}
        }
    }
    assert from_ejson(typed) == {"uid": Binary.from_uuid(value)}


def test_dates_serialize_as_utc_with_z_in_plain_form_and_date_tag_in_typed() -> (
    None
):
    aware = dt.datetime(2026, 1, 2, 3, 4, 5, 678000, tzinfo=dt.UTC)
    assert to_ejson(aware) == "2026-01-02T03:04:05.678Z"
    east = dt.datetime(
        2026, 1, 2, 5, 4, 5, 678000, tzinfo=dt.timezone(dt.timedelta(hours=2))
    )
    assert to_ejson(east) == "2026-01-02T03:04:05.678Z"
    assert to_ejson(aware, typed=True) == {"$date": "2026-01-02T03:04:05.678Z"}

    naive = dt.datetime(2026, 1, 2)
    assert to_ejson(naive) == "2026-01-02T00:00:00.000Z"
    assert to_ejson(naive, typed=True) == {"$date": "2026-01-02T00:00:00Z"}


@pytest.mark.parametrize(
    "value, word",
    [(math.nan, "NaN"), (math.inf, "Infinity"), (-math.inf, "-Infinity")],
)
@pytest.mark.parametrize("typed", [False, True])
def test_nan_and_infinity_are_number_double_objects(
    value: float, word: str, typed: bool
) -> None:
    got = to_ejson(value, typed=typed)
    assert got == {"$numberDouble": word}
    text = json.dumps(
        {"score": to_ejson({"score": value}, typed=typed)["score"]}
    )
    assert json.loads(text, parse_constant=_refuse_constant) == {
        "score": {"$numberDouble": word}
    }
    back = from_ejson(got)
    assert isinstance(back, float)
    assert (math.isnan(back) and math.isnan(value)) or back == value


@pytest.mark.parametrize("typed", [False, True])
def test_float_subclass_with_custom_repr_is_still_number_double(
    typed: bool,
) -> None:
    assert to_ejson(CustomFloat("nan"), typed=typed) == {
        "$numberDouble": "NaN"
    }
    assert to_ejson(CustomFloat("inf"), typed=typed) == {
        "$numberDouble": "Infinity"
    }
    assert to_ejson(CustomFloat("-inf"), typed=typed) == {
        "$numberDouble": "-Infinity"
    }
    assert to_ejson(CustomFloat("1.5"), typed=typed) == 1.5


# ------------------------------------------------------------ depth limits


def test_input_deeper_than_100_levels_is_refused_with_hint() -> None:
    with pytest.raises(AccessError) as caught:
        from_ejson(_nested_dict(5000))
    assert "100" in caught.value.message
    assert caught.value.beanie_hint


def test_input_of_100_levels_is_read_and_101_is_refused() -> None:
    assert isinstance(from_ejson(_nested_dict(99)), dict)
    with pytest.raises(AccessError, match="100"):
        from_ejson(_nested_dict(100))


def test_depth_counts_lists_tuples_and_empty_containers() -> None:
    assert isinstance(from_ejson(_nested_list(99)), list)
    with pytest.raises(AccessError, match="100"):
        from_ejson(_nested_list(100))
    with pytest.raises(AccessError, match="100"):
        from_ejson(_nested_tuple(100))


def test_stored_document_of_100_levels_is_written_inside_a_result() -> None:
    document = _nested_dict(99)
    result = to_ejson({"documents": [document], "count": 1})
    assert result["count"] == 1


def test_output_deeper_than_limit_and_wrapping_is_refused() -> None:
    with pytest.raises(AccessError, match="nested"):
        to_ejson(_nested_dict(5000))
    assert isinstance(to_ejson(_nested_dict(OUTPUT_WRAPPING + 99)), dict)
    with pytest.raises(AccessError, match="nested"):
        to_ejson(_nested_dict(OUTPUT_WRAPPING + 100))


def test_depth_parameter_is_keyword_only() -> None:
    args: tuple[Any, ...] = ({}, 5)
    with pytest.raises(TypeError):
        from_ejson(*args)


# ----------------------------------------------------------- regex & errors


def test_regex_with_another_operator_keeps_both() -> None:
    read = from_ejson({"name": {"$regex": "^a", "$ne": "abc"}})
    assert read == {"name": {"$regex": "^a", "$ne": "abc"}}


def test_regex_with_options_and_another_operator_keeps_all_three() -> None:
    value = {"name": {"$regex": "^a", "$options": "i", "$ne": "abc"}}
    assert from_ejson(value) == value


def test_regex_with_options_alone_becomes_bson_regex() -> None:
    read = from_ejson({"name": {"$regex": "^a", "$options": "i"}})
    assert isinstance(read["name"], Regex)
    assert read["name"].pattern == "^a"


def test_other_operators_next_to_regex_still_convert_extended_json() -> None:
    read = from_ejson({"tag": {"$regex": "a", "$nin": [{"$oid": OID}]}})
    assert read == {"tag": {"$regex": "a", "$nin": [ObjectId(OID)]}}


@pytest.mark.parametrize(
    "bad, word",
    [
        ({"_id": {"$oid": "zz"}}, "$oid"),
        ({"_id": {"$oid": OID, "extra": 1}}, "$oid"),
        ({"name": {"$regex": "a", "$options": 5}}, "$options"),
        ({"name": {"$minKey": 2}}, "$minKey"),
        ({"when": {"$date": "nope"}}, "$date"),
        ({"count": {"$numberLong": "x"}}, "$numberLong"),
        ({"uid": {"$uuid": "x"}}, "$uuid"),
        ({"raw": {"$binary": {"base64": "!!", "subType": "zz"}}}, "$binary"),
        ({"ts": {"$timestamp": {}}}, "$timestamp"),
        ({"price": {"$numberDecimal": "abc"}}, "$numberDecimal"),
    ],
)
def test_invalid_extended_json_raises_access_error_with_hint(
    bad: dict[str, Any], word: str
) -> None:
    with pytest.raises(AccessError) as caught:
        from_ejson(bad)
    assert word in str(caught.value)
    assert caught.value.beanie_hint


# ---------------------------------------------------------- from_json_text


def test_from_json_text_reads_extended_json_text() -> None:
    text = (
        '{"ref": {"$oid": "65f000000000000000000001"}, '
        '"nums": [1, {"$numberDouble": "NaN"}]}'
    )
    found = from_json_text(text)
    assert found["ref"] == ObjectId("65f000000000000000000001")
    assert found["nums"][0] == 1
    assert math.isnan(found["nums"][1])


def test_from_json_text_refuses_malformed_json_with_value_error() -> None:
    with pytest.raises(ValueError):
        from_json_text("{not json")


def test_from_json_text_refuses_excessive_nesting_with_access_error() -> None:
    text = "[" * (MAX_DEPTH + 5) + "]" * (MAX_DEPTH + 5)
    with pytest.raises(AccessError, match="nested"):
        from_json_text(text)


# ------------------------------------------------------------ id coercion


def test_object_id_strings_are_converted() -> None:
    assert coerce_ids({"_id": OID}, "objectId") == {"_id": ObjectId(OID)}


def test_conversion_reaches_operators_and_logic() -> None:
    result = coerce_ids(
        {
            "$or": [
                {"_id": {"$in": [OID, OID]}},
                {"_id": {"$ne": OID}},
                {"other": OID},
            ]
        },
        "objectId",
    )
    first, second, third = result["$or"]
    assert first == {"_id": {"$in": [ObjectId(OID), ObjectId(OID)]}}
    assert second == {"_id": {"$ne": ObjectId(OID)}}
    assert third == {"other": OID}


def test_invalid_object_id_raises_access_error_with_hint() -> None:
    with pytest.raises(AccessError, match="not a valid ObjectId") as caught:
        coerce_ids({"_id": "nope"}, "objectId")
    assert caught.value.beanie_hint


def test_integer_ids_coerce_or_refuse() -> None:
    assert coerce_ids({"_id": "42"}, "int") == {"_id": 42}
    with pytest.raises(AccessError, match="integer"):
        coerce_ids({"_id": "abc"}, "int")


def test_uuid_ids_coerce_to_binary_subtype_4() -> None:
    uid = uuid.UUID(int=7)
    assert coerce_ids({"_id": str(uid)}, "uuid") == {
        "_id": Binary.from_uuid(uid)
    }


def test_string_ids_and_unknown_kinds_are_left_alone() -> None:
    assert coerce_ids({"_id": OID}, "string") == {"_id": OID}
    assert coerce_ids({"_id": OID}, None) == {"_id": OID}


def test_values_that_are_already_typed_are_kept() -> None:
    oid = ObjectId(OID)
    assert coerce_ids({"_id": oid}, "objectId") == {"_id": oid}


def test_string_id_under_not_is_coerced() -> None:
    found = coerce_ids({"_id": {"$not": {"$eq": OID}}}, "objectId")
    assert found == {"_id": {"$not": {"$eq": ObjectId(OID)}}}


def test_string_id_under_unsupported_operator_is_refused_with_hint() -> None:
    with pytest.raises(AccessError) as caught:
        coerce_ids({"_id": {"$mod": OID}}, "objectId")
    assert caught.value.beanie_hint is not None
    assert "$oid" in caught.value.beanie_hint


def test_operators_with_word_or_flag_meaning_are_kept() -> None:
    value = {"_id": {"$type": "objectId", "$exists": True}}
    assert coerce_ids(value, "objectId") == value


def test_coerce_ids_does_not_mutate_input() -> None:
    query = {"_id": OID}
    coerce_ids(query, "objectId")
    assert query == {"_id": OID}


def test_a_long_is_a_plain_number_unless_the_caller_asks_for_longs() -> None:
    assert to_ejson({"n": Int64(7)}) == {"n": 7}
    assert to_ejson({"n": Int64(7)}, typed=True) == {"n": 7}
    kept = to_ejson({"n": [Int64(7), 8]}, typed=True, longs=True)
    assert kept == {"n": [{"$numberLong": "7"}, 8]}
    back = from_ejson(kept)
    assert type(back["n"][0]) is Int64
    assert type(back["n"][1]) is int


def test_the_plain_form_of_an_id_is_a_text_and_the_typed_form_is_not() -> None:
    oid = ObjectId()
    assert to_ejson(oid) == str(oid)
    assert to_ejson(oid, typed=True) == {"$oid": str(oid)}
