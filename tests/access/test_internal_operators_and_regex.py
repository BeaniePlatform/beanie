"""Refusal of `$_internal*` operators and `$jsonSchema` regex under `allow_regex=False`."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie._modes import Mode
from beanie.exceptions import BeanieError, PolicyError
from beanie.platform.access._audit import MemoryAudit
from beanie.platform.access._policy import Policy
from beanie.platform.access._service import DataService
from beanie.platform.access._validate import (
    validate_filter,
    validate_pipeline,
    validate_projection,
    validate_update,
)
from tests.support.database import init_on, scratch_database

pytestmark = pytest.mark.feature


class CatalogItem(Document):
    sku: str
    label: str
    pattern: str = "plain"
    internal_note: str = "ok"


COLL = "CatalogItem"
READ = Policy(mode=Mode.READ_ONLY)
FULL = Policy(mode=Mode.FULL)
NO_REGEX = Policy(mode=Mode.READ_ONLY, allow_regex=False)

JS_EMIT: dict[str, Any] = {
    "$_internalJsEmit": {
        "eval": "function() { return 1; }",
        "this": "$$ROOT",
    }
}
JS_REDUCE: dict[str, Any] = {
    "$_internalJsReduce": {
        "data": {"k": "a", "values": [1]},
        "eval": "function(k, v) { return v.length; }",
    }
}
INTERNAL_STATS: dict[str, Any] = {"$_internalAllCollectionStats": {}}
CUSTOM_INTERNAL: dict[str, Any] = {"$_internalCustomProbe": {"flag": 1}}
MIXED_CASE_CUSTOM: dict[str, Any] = {"$_INTERNALCustomProbe": {"flag": 1}}


@pytest.fixture
async def catalog_db() -> AsyncIterator[AsyncDatabase[Any]]:
    async with scratch_database("access_internal_ops_regex") as db:
        await init_on(db, CatalogItem)
        await db[COLL].insert_many(
            [
                {
                    "sku": "sku-A1",
                    "label": "alpha",
                    "pattern": "plain",
                    "internal_note": "ok",
                },
                {
                    "sku": "sku-B2",
                    "label": "beta",
                    "pattern": "striped",
                    "internal_note": "ok",
                },
            ]
        )
        yield db


def _service(db: AsyncDatabase[Any], policy: Policy) -> DataService:
    return DataService(
        db, policy, audit=MemoryAudit(), models={COLL: CatalogItem}
    )


def _assert_internal_policy_error(exc: PolicyError, operator: str) -> None:
    assert isinstance(exc, BeanieError)
    text = str(exc)
    assert operator in text
    assert "never allowed" in text.lower()
    hint = exc.beanie_hint or ""
    assert "operator" in hint.lower()


def _assert_regex_policy_error(exc: PolicyError) -> None:
    assert isinstance(exc, BeanieError)
    assert "regex" in str(exc).lower()
    hint = exc.beanie_hint or ""
    assert "equality" in hint.lower()
    assert "range" in hint.lower()


# ------------------------------------------------ $_internal* in DataService


@pytest.mark.parametrize(
    "operator, pipeline",
    [
        ("$_internalAllCollectionStats", [INTERNAL_STATS]),
        ("$_internalCustomProbe", [CUSTOM_INTERNAL]),
        ("$_internalJsEmit", [{"$project": {"out": JS_EMIT}}]),
        (
            "$_internalJsReduce",
            [{"$group": {"_id": None, "out": JS_REDUCE}}],
        ),
        (
            "$_internalAllCollectionStats",
            [{"$project": {"out": INTERNAL_STATS}}],
        ),
        (
            "$_internalCustomProbe",
            [{"$project": {"out": CUSTOM_INTERNAL}}],
        ),
        (
            "$_INTERNALCustomProbe",
            [{"$project": {"out": MIXED_CASE_CUSTOM}}],
        ),
        (
            "$_internalJsEmit",
            [{"$facet": {"branch": [{"$project": {"out": JS_EMIT}}]}}],
        ),
        (
            "$_internalJsReduce",
            [
                {
                    "$facet": {
                        "branch": [
                            {"$group": {"_id": None, "out": JS_REDUCE}}
                        ]
                    }
                }
            ],
        ),
        (
            "$_internalAllCollectionStats",
            [{"$facet": {"branch": [INTERNAL_STATS]}}],
        ),
        (
            "$_internalJsEmit",
            [
                {
                    "$unionWith": {
                        "coll": COLL,
                        "pipeline": [{"$project": {"out": JS_EMIT}}],
                    }
                }
            ],
        ),
        (
            "$_internalJsReduce",
            [
                {
                    "$lookup": {
                        "from": COLL,
                        "as": "joined",
                        "pipeline": [
                            {"$group": {"_id": None, "out": JS_REDUCE}}
                        ],
                    }
                }
            ],
        ),
        ("$_internalJsEmit", [{"$match": {"$expr": JS_EMIT}}]),
        ("$_internalJsReduce", [{"$match": {"$expr": JS_REDUCE}}]),
        (
            "$_internalAllCollectionStats",
            [{"$match": {"$expr": INTERNAL_STATS}}],
        ),
        (
            "$_internalCustomProbe",
            [{"$match": {"$expr": CUSTOM_INTERNAL}}],
        ),
    ],
)
async def test_aggregate_refuses_internal_operators(
    catalog_db: AsyncDatabase[Any],
    operator: str,
    pipeline: list[dict[str, Any]],
) -> None:
    service = _service(catalog_db, READ)
    with pytest.raises(PolicyError) as caught:
        await service.aggregate(COLL, pipeline)
    _assert_internal_policy_error(caught.value, operator)


@pytest.mark.parametrize(
    "operator, query",
    [
        ("$_internalJsEmit", JS_EMIT),
        ("$_internalJsReduce", JS_REDUCE),
        ("$_internalAllCollectionStats", INTERNAL_STATS),
        ("$_internalCustomProbe", CUSTOM_INTERNAL),
        ("$_INTERNALCustomProbe", MIXED_CASE_CUSTOM),
        ("$_internalJsEmit", {"$expr": JS_EMIT}),
        ("$_internalJsReduce", {"$expr": JS_REDUCE}),
        ("$_internalAllCollectionStats", {"$expr": INTERNAL_STATS}),
        ("$_internalCustomProbe", {"$expr": CUSTOM_INTERNAL}),
    ],
)
async def test_find_and_count_refuse_internal_operators(
    catalog_db: AsyncDatabase[Any],
    operator: str,
    query: dict[str, Any],
) -> None:
    service = _service(catalog_db, READ)
    with pytest.raises(PolicyError) as find_err:
        await service.find(COLL, query)
    _assert_internal_policy_error(find_err.value, operator)

    with pytest.raises(PolicyError) as count_err:
        await service.count(COLL, query)
    _assert_internal_policy_error(count_err.value, operator)


@pytest.mark.parametrize(
    "operator, pipeline",
    [
        ("$_internalAllCollectionStats", [INTERNAL_STATS]),
        ("$_internalCustomProbe", [CUSTOM_INTERNAL]),
        ("$_internalJsEmit", [{"$project": {"out": JS_EMIT}}]),
        ("$_internalJsReduce", [{"$match": {"$expr": JS_REDUCE}}]),
        (
            "$_internalAllCollectionStats",
            [{"$match": {"$expr": INTERNAL_STATS}}],
        ),
    ],
)
async def test_explain_refuses_internal_operators(
    catalog_db: AsyncDatabase[Any],
    operator: str,
    pipeline: list[dict[str, Any]],
) -> None:
    service = _service(catalog_db, READ)
    with pytest.raises(PolicyError) as caught:
        await service.explain(COLL, pipeline)
    _assert_internal_policy_error(caught.value, operator)


def test_validators_refuse_internal_operators_even_in_full_mode_and_mixed_case() -> (
    None
):
    with pytest.raises(PolicyError) as filt_err:
        validate_filter({"$expr": MIXED_CASE_CUSTOM}, FULL)
    _assert_internal_policy_error(filt_err.value, "$_INTERNALCustomProbe")

    with pytest.raises(PolicyError) as pipe_err:
        validate_pipeline([{"$project": {"out": MIXED_CASE_CUSTOM}}], FULL)
    _assert_internal_policy_error(pipe_err.value, "$_INTERNALCustomProbe")

    with pytest.raises(PolicyError) as proj_err:
        validate_projection({"out": CUSTOM_INTERNAL}, FULL)
    _assert_internal_policy_error(proj_err.value, "$_internalCustomProbe")

    with pytest.raises(PolicyError) as upd_err:
        validate_update({"$set": {"out": CUSTOM_INTERNAL}}, FULL)
    _assert_internal_policy_error(upd_err.value, "$_internalCustomProbe")


async def test_non_prefix_internal_field_names_are_still_allowed(
    catalog_db: AsyncDatabase[Any],
) -> None:
    assert validate_filter({"_internal": 1, "internal_note": "ok"}, READ) == ()
    service = _service(catalog_db, READ)
    page = await service.find(COLL, {"internal_note": "ok"})
    assert len(page.documents) == 2


# ----------------------------------------- $jsonSchema regex under allow_regex


JSONSCHEMA_REGEX_FILTERS: list[dict[str, Any]] = [
    {"$jsonSchema": {"pattern": "^sku-A"}},
    {
        "$jsonSchema": {
            "patternProperties": {"^sku": {"bsonType": "string"}}
        }
    },
    {"$jsonSchema": {"properties": {"sku": {"pattern": "^sku-A"}}}},
    {
        "$jsonSchema": {
            "allOf": [{"properties": {"sku": {"pattern": "^sku-A"}}}]
        }
    },
    {
        "$jsonSchema": {
            "anyOf": [
                {"patternProperties": {"^label": {"bsonType": "string"}}}
            ]
        }
    },
    {
        "$jsonSchema": {
            "properties": {"tags": {"items": {"pattern": "^v"}}}
        }
    },
    {"$jsonSchema": {"additionalProperties": {"pattern": "^x"}}},
    {
        "$and": [
            {"sku": "sku-A1"},
            {"$jsonSchema": {"properties": {"sku": {"pattern": "^sku-A"}}}},
        ]
    },
    {
        "$or": [
            {
                "$jsonSchema": {
                    "patternProperties": {"^sku": {"bsonType": "string"}}
                }
            }
        ]
    },
    {
        "$nor": [
            {"$jsonSchema": {"properties": {"label": {"pattern": "^z"}}}}
        ]
    },
]


@pytest.mark.parametrize("query", JSONSCHEMA_REGEX_FILTERS)
async def test_allow_regex_false_refuses_jsonschema_pattern_in_find_count_aggregate(
    catalog_db: AsyncDatabase[Any], query: dict[str, Any]
) -> None:
    service = _service(catalog_db, NO_REGEX)

    with pytest.raises(PolicyError) as find_err:
        await service.find(COLL, query)
    _assert_regex_policy_error(find_err.value)

    with pytest.raises(PolicyError) as count_err:
        await service.count(COLL, query)
    _assert_regex_policy_error(count_err.value)

    with pytest.raises(PolicyError) as agg_err:
        await service.aggregate(COLL, [{"$match": query}])
    _assert_regex_policy_error(agg_err.value)


@pytest.mark.parametrize(
    "pipeline",
    [
        [
            {
                "$facet": {
                    "branch": [
                        {
                            "$match": {
                                "$jsonSchema": {
                                    "properties": {
                                        "sku": {"pattern": "^sku-A"}
                                    }
                                }
                            }
                        }
                    ]
                }
            }
        ],
        [
            {
                "$lookup": {
                    "from": COLL,
                    "as": "joined",
                    "pipeline": [
                        {
                            "$match": {
                                "$jsonSchema": {
                                    "patternProperties": {
                                        "^sku": {"bsonType": "string"}
                                    }
                                }
                            }
                        }
                    ],
                }
            }
        ],
        [
            {
                "$unionWith": {
                    "coll": COLL,
                    "pipeline": [
                        {
                            "$match": {
                                "$and": [
                                    {
                                        "$jsonSchema": {
                                            "properties": {
                                                "sku": {"pattern": "^sku-A"}
                                            }
                                        }
                                    }
                                ]
                            }
                        }
                    ],
                }
            }
        ],
    ],
)
async def test_allow_regex_false_refuses_jsonschema_pattern_in_subpipelines(
    catalog_db: AsyncDatabase[Any], pipeline: list[dict[str, Any]]
) -> None:
    service = _service(catalog_db, NO_REGEX)
    with pytest.raises(PolicyError) as caught:
        await service.aggregate(COLL, pipeline)
    _assert_regex_policy_error(caught.value)


async def test_allow_regex_true_permits_jsonschema_pattern_and_pattern_properties(
    catalog_db: AsyncDatabase[Any],
) -> None:
    service = _service(catalog_db, READ)
    pattern_query = {
        "$jsonSchema": {"properties": {"sku": {"pattern": "^sku-A"}}}
    }
    pattern_props_query = {
        "$jsonSchema": {
            "patternProperties": {"^sku$": {"bsonType": "string"}}
        }
    }

    page = await service.find(COLL, pattern_query)
    assert [doc["sku"] for doc in page.documents] == ["sku-A1"]

    matched = await service.count(COLL, pattern_props_query)
    assert matched == 2

    agg_page = await service.aggregate(COLL, [{"$match": pattern_query}])
    assert [doc["sku"] for doc in agg_page.documents] == ["sku-A1"]


async def test_allow_regex_false_still_allows_plain_pattern_field_and_non_regex_jsonschema(
    catalog_db: AsyncDatabase[Any],
) -> None:
    service = _service(catalog_db, NO_REGEX)

    by_field = await service.find(COLL, {"pattern": "plain"})
    assert [doc["sku"] for doc in by_field.documents] == ["sku-A1"]

    by_schema = await service.find(COLL, {"$jsonSchema": {"required": ["sku"]}})
    assert len(by_schema.documents) == 2
