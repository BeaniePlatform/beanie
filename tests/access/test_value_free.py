"""Value-free detail shaping for filters, updates, and aggregation pipelines.

`_value_free` keeps field names and operators while replacing values with `...`,
preserving `None`, bounding depth/keys/items/key-length, and treating `$`-prefixed
strings as values in filters, updates, and value-taking pipeline stages.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

import pytest

from beanie.platform.access._shape import _value_free

pytestmark = pytest.mark.unit

HASH = "$2b$12$abcdefghijklmnopqrstuv"


def test_a_dollar_text_in_a_filter_or_an_update_is_a_value() -> None:
    assert _value_free({"token": "$s3cret", "price": "$5.00"}) == {
        "token": "...",
        "price": "...",
    }
    assert _value_free({"$set": {"hash": HASH}}) == {"$set": {"hash": "..."}}


def test_a_dollar_text_in_a_pipeline_is_a_name() -> None:
    stage = [{"$group": {"_id": "$city", "n": {"$sum": 1}}}]
    assert _value_free(stage, names=True) == [
        {"$group": {"_id": "$city", "n": {"$sum": "..."}}}
    ]


def test_null_stays_null_and_the_shape_is_bounded() -> None:
    assert _value_free({"a": None}) == {"a": None}
    assert _value_free({"a": [1, 2, 3] * 40})["a"][-1].startswith("...")
    deep: dict[str, Any] = {}
    node = deep
    for _ in range(30):
        node["x"] = {}
        node = node["x"]
    assert "[too deep]" in str(_value_free(deep))
    key = "k" * 5000
    assert len(next(iter(_value_free({key: 1})))) == 1000
    wide = _value_free({f"f{i}": i for i in range(300)})
    assert len(wide) <= 101


def test_a_dollar_text_under_match_is_a_value() -> None:
    out = _value_free(
        [{"$match": {"hash": "$2b$12$abc"}}, {"$project": {"x": "$secret"}}],
        names=True,
    )
    assert out[0] == {"$match": {"hash": "..."}}
    assert out[1] == {"$project": {"x": "$secret"}}


def test_a_dollar_text_under_literal_is_a_value() -> None:
    out = _value_free([{"$addFields": {"k": {"$literal": "$s"}}}], names=True)
    assert out == [{"$addFields": {"k": {"$literal": "..."}}}]


def test_a_dollar_text_in_the_other_value_stages_is_a_value() -> None:
    out = _value_free(
        [
            {"$documents": [{"h": "$2b$12$x"}]},
            {"$geoNear": {"query": {"h": "$2b$"}}},
            {"$search": {"text": {"query": "$sec"}}},
        ],
        names=True,
    )
    assert out == [
        {"$documents": [{"h": "..."}]},
        {"$geoNear": {"query": {"h": "..."}}},
        {"$search": {"text": {"query": "..."}}},
    ]


def test_a_dollar_text_in_bucket_boundaries_and_default_is_a_value() -> None:
    out = _value_free(
        [
            {
                "$bucket": {
                    "groupBy": "$h",
                    "boundaries": [HASH, "$zzz"],
                    "default": HASH,
                    "output": {"n": {"$sum": 1}, "who": {"$first": "$name"}},
                }
            }
        ],
        names=True,
    )
    assert out == [
        {
            "$bucket": {
                "groupBy": "$h",
                "boundaries": ["...", "..."],
                "default": "...",
                "output": {"n": {"$sum": "..."}, "who": {"$first": "$name"}},
            }
        }
    ]


def test_a_dollar_text_in_densify_range_bounds_is_a_value() -> None:
    out = _value_free(
        [
            {
                "$densify": {
                    "field": "$ts",
                    "range": {"step": 1, "bounds": [HASH, HASH]},
                }
            }
        ],
        names=True,
    )
    assert out == [
        {
            "$densify": {
                "field": "$ts",
                "range": {"step": "...", "bounds": ["...", "..."]},
            }
        }
    ]


def test_bucket_inside_a_facet_keeps_the_same_rule() -> None:
    out = _value_free(
        [
            {
                "$facet": {
                    "a": [{"$bucket": {"groupBy": "$h", "boundaries": [HASH]}}]
                }
            }
        ],
        names=True,
    )
    assert out == [
        {
            "$facet": {
                "a": [{"$bucket": {"groupBy": "$h", "boundaries": ["..."]}}]
            }
        }
    ]


def test_a_default_of_another_operator_stays_a_field_path() -> None:
    out = _value_free(
        [
            {
                "$addFields": {
                    "k": {"$switch": {"branches": [], "default": "$other"}}
                }
            }
        ],
        names=True,
    )
    assert out == [
        {
            "$addFields": {
                "k": {"$switch": {"branches": [], "default": "$other"}}
            }
        }
    ]


def test_bucket_inside_a_union_with_keeps_the_same_rule() -> None:
    out = _value_free(
        [
            {
                "$unionWith": {
                    "coll": "other",
                    "pipeline": [
                        {
                            "$bucket": {
                                "groupBy": "$h",
                                "boundaries": [HASH],
                                "default": HASH,
                            }
                        }
                    ],
                }
            }
        ],
        names=True,
    )
    assert out == [
        {
            "$unionWith": {
                "coll": "...",
                "pipeline": [
                    {
                        "$bucket": {
                            "groupBy": "$h",
                            "boundaries": ["..."],
                            "default": "...",
                        }
                    }
                ],
            }
        }
    ]


def test_densify_bounds_of_dates_and_texts_are_values() -> None:
    out = _value_free(
        [
            {
                "$densify": {
                    "field": "ts",
                    "range": {
                        "step": 1,
                        "bounds": [datetime(2026, 1, 1), HASH],
                    },
                }
            },
            {"$densify": {"field": "ts", "range": {"bounds": "full"}}},
        ],
        names=True,
    )
    assert out[0]["$densify"]["range"]["bounds"] == ["...", "..."]
    assert out[1]["$densify"]["range"]["bounds"] == "..."


def test_a_nested_default_of_a_bucket_is_all_values() -> None:
    out = _value_free(
        [
            {
                "$bucket": {
                    "groupBy": "$h",
                    "boundaries": [1, 2],
                    "default": {"$concat": [HASH, "$h"], "k": {"x": HASH}},
                }
            }
        ],
        names=True,
    )
    assert out[0]["$bucket"]["default"] == {
        "$concat": ["...", "..."],
        "k": {"x": "..."},
    }
    assert out[0]["$bucket"]["groupBy"] == "$h"


def test_a_field_named_like_an_operand_keeps_its_behaviour() -> None:
    out = _value_free(
        [
            {"$project": {"boundaries": "$h", "default": "$d"}},
            {"$match": {"boundaries": HASH, "bounds": HASH}},
            {"$group": {"_id": "$range", "bounds": {"$first": "$b"}}},
            {"$addFields": {"range": {"bounds": "$b"}}},
        ],
        names=True,
    )
    assert out == [
        {"$project": {"boundaries": "$h", "default": "$d"}},
        {"$match": {"boundaries": "...", "bounds": "..."}},
        {"$group": {"_id": "$range", "bounds": {"$first": "$b"}}},
        {"$addFields": {"range": {"bounds": "$b"}}},
    ]


def test_a_dollar_text_under_const_is_a_value() -> None:
    out = _value_free([{"$addFields": {"k": {"$const": HASH}}}], names=True)
    assert out == [{"$addFields": {"k": {"$const": "..."}}}]


def test_const_inside_a_facet_and_with_a_dict_is_a_value() -> None:
    out = _value_free(
        [
            {
                "$facet": {
                    "a": [
                        {"$project": {"x": {"$const": HASH}}},
                        {
                            "$project": {
                                "y": {"$const": {"h": HASH, "p": "$pw"}}
                            }
                        },
                    ]
                }
            }
        ],
        names=True,
    )
    assert out == [
        {
            "$facet": {
                "a": [
                    {"$project": {"x": {"$const": "..."}}},
                    {"$project": {"y": {"$const": {"h": "...", "p": "..."}}}},
                ]
            }
        }
    ]


def test_a_field_path_next_to_const_stays_visible() -> None:
    out = _value_free(
        [{"$project": {"x": {"$const": HASH}, "y": "$city"}}], names=True
    )
    assert out == [{"$project": {"x": {"$const": "..."}, "y": "$city"}}]
