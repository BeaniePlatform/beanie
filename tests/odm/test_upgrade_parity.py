"""Real-MongoDB regression tests for 2.x -> 3.0 upgrade parity (UP-101)."""

from __future__ import annotations

from typing import Any

import pytest

from beanie import Document
from beanie.exceptions import QueryError
from beanie.fields import ref
from beanie.operators import Expr
from tests.support.database import init

pytestmark = pytest.mark.feature


class Crate(Document):
    name: str
    qty: int = 0


def _assert_agg_expr_hint(error: QueryError) -> None:
    message = str(error)
    assert "AggExpr" in message, message
    assert "str(" in message or 'f"$' in message, message


async def test_document_aggregate_refuses_agg_expr_with_hint() -> None:
    """UP-101: '$' + Model.field in Document.aggregate raises QueryError naming AggExpr."""
    async with init(Crate):
        await Crate(name="alpha", qty=3).insert()
        await Crate(name="beta", qty=4).insert()

        with pytest.raises(QueryError) as exc_info:
            await Crate.aggregate(
                [
                    {
                        "$group": {
                            "_id": None,
                            "total": {"$sum": "$" + ref(Crate.qty)},
                        }
                    }
                ]
            ).to_list()
        _assert_agg_expr_hint(exc_info.value)

        rows = await Crate.aggregate(
            [
                {
                    "$group": {
                        "_id": None,
                        "total": {"$sum": f"${ref(Crate.qty)}"},
                    }
                }
            ]
        ).to_list()
        assert rows == [{"_id": None, "total": 7}]


async def test_find_aggregate_refuses_agg_expr_with_hint() -> None:
    """UP-101: '$' + Model.field in find().aggregate raises QueryError naming AggExpr."""
    async with init(Crate):
        await Crate(name="alpha", qty=3).insert()
        await Crate(name="beta", qty=4).insert()

        with pytest.raises(QueryError) as exc_info:
            await (
                Crate.find(ref(Crate.qty) > 0)
                .aggregate(
                    [
                        {
                            "$group": {
                                "_id": None,
                                "total": {"$sum": "$" + ref(Crate.qty)},
                            }
                        }
                    ]
                )
                .to_list()
            )
        _assert_agg_expr_hint(exc_info.value)

        rows = (
            await Crate.find(ref(Crate.qty) > 0)
            .aggregate(
                [
                    {
                        "$group": {
                            "_id": None,
                            "total": {"$sum": "$" + str(ref(Crate.qty))},
                        }
                    }
                ]
            )
            .to_list()
        )
        assert rows == [{"_id": None, "total": 7}]


async def test_update_pipeline_refuses_agg_expr_with_hint() -> None:
    """UP-101: '$' + Model.field in an update pipeline raises QueryError naming AggExpr."""
    async with init(Crate):
        await Crate(name="alpha", qty=3).insert()

        bad_pipeline: Any = [
            {"$set": {"name": {"$concat": ["$" + ref(Crate.name), "!"]}}}
        ]
        with pytest.raises(QueryError) as exc_info:
            await Crate.find(ref(Crate.name) == "alpha").update(bad_pipeline)
        _assert_agg_expr_hint(exc_info.value)

        good_pipeline: Any = [
            {"$set": {"name": {"$concat": [f"${ref(Crate.name)}", "!"]}}}
        ]
        await Crate.find(ref(Crate.name) == "alpha").update(good_pipeline)
        updated = await Crate.find_one(ref(Crate.qty) == 3)
        assert updated is not None
        assert updated.name == "alpha!"


async def test_expr_operator_refuses_agg_expr_with_hint() -> None:
    """UP-101: '$' + Model.field in Expr(...) raises QueryError naming AggExpr."""
    async with init(Crate):
        await Crate(name="alpha", qty=1).insert()
        await Crate(name="beta", qty=5).insert()

        with pytest.raises(QueryError) as exc_info:
            await Crate.find(
                Expr({"$gt": ["$" + ref(Crate.qty), 2]})
            ).to_list()
        _assert_agg_expr_hint(exc_info.value)

        found = await Crate.find(
            Expr({"$gt": [f"${ref(Crate.qty)}", 2]})
        ).to_list()
        assert [row.name for row in found] == ["beta"]
