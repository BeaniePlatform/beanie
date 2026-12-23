"""Differential conformance tests for Extended JSON and MongoDB URI scrubbing.

Covers:
1. `beanie._codec.ejson` (`to_ejson(typed=True)` / `from_ejson`) vs `bson.json_util`
   across all BSON types, non-finite floats, and nested `$regex` query filters.
2. `beanie._odm.utils.error_text.scrub_uri` across special-char, percent-encoded,
   multi-host, and RFC 3986 case-insensitive URI schemes.
"""

from __future__ import annotations

import datetime as dt
import json
import math
import uuid
from typing import Any

import pytest
from bson import (
    Binary,
    Decimal128,
    Int64,
    MaxKey,
    MinKey,
    ObjectId,
    Regex,
    Timestamp,
    json_util,
)
from bson.binary import UuidRepresentation

from beanie._codec.ejson import from_ejson, from_json_text, to_ejson
from beanie._odm.utils.error_text import scrub_uri

pytestmark = pytest.mark.unit

RELAXED_STANDARD = json_util.JSONOptions(
    json_mode=json_util.JSONMode.RELAXED,
    uuid_representation=UuidRepresentation.STANDARD,
)
CANONICAL_STANDARD = json_util.JSONOptions(
    json_mode=json_util.JSONMode.CANONICAL,
    uuid_representation=UuidRepresentation.STANDARD,
)


def _uri(scheme: str, rest: str) -> str:
    return f"{scheme}://{rest}"


# ------------------------------------------- 1. Extended JSON vs bson.json_util


@pytest.mark.parametrize(
    "value",
    [
        ObjectId("65f0c0ffee0123456789abcd"),
        dt.datetime(2026, 6, 1, 12, 34, 56, 789000, tzinfo=dt.UTC),
        dt.datetime(1969, 12, 31, 23, 59, 59, tzinfo=dt.UTC),
        Decimal128("12345.6789"),
        Decimal128("-0.0001"),
        Binary(b"\x00\x01\x02\xff", 0),
        Binary(b"custom-bin", 128),
        uuid.UUID("12345678-1234-5678-1234-567812345678"),
        Int64(2**40 + 7),
        Regex("^beanie-[0-9]+$", "im"),
        Timestamp(1_700_000_000, 42),
        MinKey(),
        MaxKey(),
    ],
)
def test_to_ejson_typed_and_from_ejson_match_bson_json_util_across_bson_types(
    value: Any,
) -> None:
    beanie_out = to_ejson(value, typed=True)
    ref_out = json.loads(json_util.dumps(value, json_options=RELAXED_STANDARD))
    assert beanie_out == ref_out

    # Strict JSON encoding must succeed (no bare NaN/Infinity or raw BSON types)
    serialized = json.dumps(beanie_out, allow_nan=False)
    beanie_back = from_json_text(serialized)
    ref_back = json_util.loads(
        serialized, json_options=json_util.DEFAULT_JSON_OPTIONS
    )
    assert beanie_back == ref_back


def test_ejson_int64_longs_mode_matches_canonical_json_util() -> None:
    sample = {"small": Int64(7), "big": Int64(2**53 + 1), "plain": 42}
    typed_longs = to_ejson(sample, typed=True, longs=True)
    assert typed_longs == {
        "small": {"$numberLong": "7"},
        "big": {"$numberLong": str(2**53 + 1)},
        "plain": 42,
    }
    back = from_ejson(typed_longs)
    ref_back = json_util.loads(
        json.dumps(typed_longs), json_options=CANONICAL_STANDARD
    )
    assert type(back["small"]) is Int64
    assert type(back["big"]) is Int64
    assert back["small"] == ref_back["small"]
    assert back["big"] == ref_back["big"]
    assert type(back["plain"]) is int


@pytest.mark.parametrize(
    "value, label",
    [
        (math.nan, "NaN"),
        (math.inf, "Infinity"),
        (-math.inf, "-Infinity"),
    ],
)
def test_ejson_non_finite_floats_match_bson_json_util(
    value: float, label: str
) -> None:
    beanie_out = to_ejson(value, typed=True)
    assert beanie_out == {"$numberDouble": label}
    text = json.dumps(beanie_out, allow_nan=False)

    beanie_back = from_json_text(text)
    ref_back = json_util.loads(text, json_options=RELAXED_STANDARD)
    assert isinstance(beanie_back, float)
    assert isinstance(ref_back, float)
    if math.isnan(value):
        assert math.isnan(beanie_back)
        assert math.isnan(ref_back)
    else:
        assert beanie_back == ref_back == value


def test_ejson_preserves_nested_regex_query_filters_and_converts_sibling_values() -> (
    None
):
    oid = ObjectId("65f0c0ffee0123456789abcd")
    uid = uuid.UUID("12345678-1234-5678-1234-567812345678")
    query = {
        "$and": [
            {
                "title": {
                    "$regex": "^report",
                    "$options": "i",
                    "$ne": "report0",
                }
            },
            {"code": {"$regex": "^[A-Z]+$"}},
            {"owner_id": {"$in": [{"$oid": str(oid)}]}},
            {"trace_id": {"$uuid": str(uid)}},
        ]
    }
    parsed = from_ejson(query)
    assert parsed["$and"][0] == {
        "title": {"$regex": "^report", "$options": "i", "$ne": "report0"}
    }
    assert isinstance(parsed["$and"][1]["code"], Regex)
    assert parsed["$and"][1]["code"].pattern == "^[A-Z]+$"
    assert parsed["$and"][2] == {"owner_id": {"$in": [oid]}}
    assert parsed["$and"][3] == {"trace_id": Binary.from_uuid(uid)}


# ------------------------------------------- 2. MongoDB URI scrubbing


@pytest.mark.parametrize(
    "uri, secret_marker",
    [
        (
            _uri("mongodb", "alice:p%40ss%3Aword%2F1@db.example/app"),
            "p%40ss",
        ),
        (
            _uri(
                "mongodb",
                "svc:s3cr3t!#$@node1.example,node2.example/app?replicaSet=rs0&authSource=admin",
            ),
            "s3cr3t",
        ),
        (
            _uri(
                "mongodb+srv",
                "admin:tok_987654@cluster0.example.net/prod?retryWrites=true",
            ),
            "tok_987654",
        ),
    ],
)
def test_scrub_uri_redacts_credentials_and_multihost_uris(
    uri: str, secret_marker: str
) -> None:
    message = f"connection failed for {uri} while reading collection"
    cleaned = scrub_uri(message)
    assert secret_marker not in cleaned
    assert "node1.example" not in cleaned
    assert "cluster0.example.net" not in cleaned
    assert (
        cleaned
        == "connection failed for <redacted-uri> while reading collection"
    )


def test_scrub_uri_redacts_multiple_uris_in_one_message() -> None:
    first = _uri("mongodb", "u1:pass1@primary.example/db")
    second = _uri("mongodb+srv", "u2:pass2@secondary.example/db")
    cleaned = scrub_uri(f"primary {first} failed, fallback {second} failed")
    assert "pass1" not in cleaned
    assert "pass2" not in cleaned
    assert (
        cleaned
        == "primary <redacted-uri> failed, fallback <redacted-uri> failed"
    )


@pytest.mark.parametrize(
    "scheme", ["MONGODB", "MongoDB", "MONGODB+SRV", "MongoDb+Srv"]
)
def test_scrub_uri_redacts_case_insensitive_schemes(scheme: str) -> None:
    """RFC 3986 Section 3.1: URI schemes are case-insensitive and must still be redacted."""
    uri = _uri(scheme, "admin:topsecret@db.example/app")
    cleaned = scrub_uri(f"cannot connect to {uri}")
    assert "topsecret" not in cleaned
    assert cleaned == "cannot connect to <redacted-uri>"
