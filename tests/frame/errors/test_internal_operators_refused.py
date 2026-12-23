"""Frame `raw_stage` and `filter` refuse every `$_internal*` operator."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest
from pymongo.asynchronous.database import AsyncDatabase

from beanie import Document
from beanie.exceptions import BeanieError, QueryError
from beanie.queries import Frame
from tests.support.database import init

pytestmark = pytest.mark.feature


class InventoryItem(Document):
    sku: str
    price: float
    internal_note: str = "ok"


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
async def database() -> AsyncIterator[AsyncDatabase[Any]]:
    async with init(InventoryItem) as db:
        yield db


@pytest.mark.parametrize(
    "operator, stage",
    [
        ("$_internalAllCollectionStats", INTERNAL_STATS),
        ("$_internalCustomProbe", CUSTOM_INTERNAL),
        ("$_internalJsEmit", {"$project": {"out": JS_EMIT}}),
        ("$_internalJsReduce", {"$group": {"_id": None, "out": JS_REDUCE}}),
        ("$_internalJsEmit", {"$match": {"$expr": JS_EMIT}}),
        (
            "$_internalJsEmit",
            {"$facet": {"branch": [{"$project": {"out": JS_EMIT}}]}},
        ),
        (
            "$_internalJsReduce",
            {
                "$unionWith": {
                    "coll": "InventoryItem",
                    "pipeline": [{"$group": {"_id": None, "out": JS_REDUCE}}],
                }
            },
        ),
        (
            "$_internalAllCollectionStats",
            {
                "$lookup": {
                    "from": "InventoryItem",
                    "as": "joined",
                    "pipeline": [INTERNAL_STATS],
                }
            },
        ),
        ("$_INTERNALCustomProbe", {"$project": {"out": MIXED_CASE_CUSTOM}}),
    ],
)
def test_raw_stage_refuses_internal_operators(
    database: AsyncDatabase[Any], operator: str, stage: dict[str, Any]
) -> None:
    base = Frame(InventoryItem).filter(InventoryItem.price > 0)
    with pytest.raises(QueryError) as caught:
        base.raw_stage(stage)
    assert isinstance(caught.value, BeanieError)
    assert operator in str(caught.value)
    hint = caught.value.beanie_hint or ""
    assert "aggregate()" in hint or "driver" in hint.lower()
    assert base.get_aggregation_pipeline() == [
        {"$match": {"price": {"$gt": 0}}}
    ]


@pytest.mark.parametrize(
    "operator, query",
    [
        ("$_internalAllCollectionStats", INTERNAL_STATS),
        ("$_internalCustomProbe", CUSTOM_INTERNAL),
        ("$_internalJsEmit", {"$expr": JS_EMIT}),
        ("$_internalJsReduce", {"$expr": JS_REDUCE}),
        ("$_internalAllCollectionStats", {"$expr": INTERNAL_STATS}),
        ("$_internalJsEmit", {"$and": [{"sku": "a"}, {"$expr": JS_EMIT}]}),
        ("$_INTERNALCustomProbe", {"$expr": MIXED_CASE_CUSTOM}),
    ],
)
def test_filter_refuses_internal_operators(
    database: AsyncDatabase[Any], operator: str, query: dict[str, Any]
) -> None:
    with pytest.raises(QueryError) as caught:
        Frame(InventoryItem).filter(query)
    assert isinstance(caught.value, BeanieError)
    assert operator in str(caught.value)
    hint = caught.value.beanie_hint or ""
    assert "operator" in hint.lower()
    assert "driver" in hint.lower()


def test_non_prefix_internal_names_are_still_allowed(
    database: AsyncDatabase[Any],
) -> None:
    filtered = Frame(InventoryItem).filter({"internal_note": "ok"})
    assert filtered.get_aggregation_pipeline() == [
        {"$match": {"internal_note": "ok"}}
    ]

    staged = Frame(InventoryItem).raw_stage({"$match": {"_internal": 1}})
    assert staged.get_aggregation_pipeline() == [{"$match": {"_internal": 1}}]
